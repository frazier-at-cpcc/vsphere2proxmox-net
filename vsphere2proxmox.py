#!/usr/bin/env python3
"""
vSphere to Proxmox Network Sync
Syncs vSphere port groups to Proxmox VLAN interfaces (one-way)
"""

import sys
import logging
from typing import List, Dict, Set
from pyVim.connect import SmartConnect, Disconnect
from pyVmomi import vim
import ssl
import atexit
from proxmoxer import ProxmoxAPI
import yaml


logging.basicConfig(
    level=logging.INFO,
    format='%(asctime)s - %(levelname)s - %(message)s'
)
logger = logging.getLogger(__name__)


class vSphereClient:
    """Handle vSphere connections and port group discovery"""

    def __init__(self, host: str, user: str, password: str, verify_ssl: bool = False):
        self.host = host
        self.user = user
        self.password = password
        self.verify_ssl = verify_ssl
        self.si = None

    def connect(self):
        """Connect to vSphere"""
        try:
            context = None
            if not self.verify_ssl:
                context = ssl._create_unverified_context()

            self.si = SmartConnect(
                host=self.host,
                user=self.user,
                pwd=self.password,
                sslContext=context
            )
            atexit.register(Disconnect, self.si)
            logger.info(f"Connected to vSphere: {self.host}")
        except Exception as e:
            logger.error(f"Failed to connect to vSphere {self.host}: {e}")
            raise

    def get_port_groups(self) -> Dict[str, int]:
        """
        Get all port groups and their VLAN IDs
        Returns: Dict mapping portgroup name to VLAN ID
        """
        if not self.si:
            raise RuntimeError("Not connected to vSphere")

        content = self.si.RetrieveContent()
        port_groups = {}

        # Get all distributed port groups
        for datacenter in content.rootFolder.childEntity:
            if hasattr(datacenter, 'networkFolder'):
                for network in datacenter.networkFolder.childEntity:
                    # Distributed vSwitch port groups
                    if isinstance(network, vim.dvs.DistributedVirtualPortgroup):
                        vlan_id = self._get_vlan_from_dvpg(network)
                        if vlan_id is not None:
                            port_groups[network.name] = vlan_id
                    # Distributed vSwitch (check children)
                    elif isinstance(network, vim.DistributedVirtualSwitch):
                        for pg in network.portgroup:
                            vlan_id = self._get_vlan_from_dvpg(pg)
                            if vlan_id is not None:
                                port_groups[pg.name] = vlan_id

        # Get standard switch port groups
        for datacenter in content.rootFolder.childEntity:
            if hasattr(datacenter, 'hostFolder'):
                hosts = self._get_all_hosts(datacenter.hostFolder)
                for host in hosts:
                    for network in host.network:
                        if isinstance(network, vim.Network):
                            # Standard port group
                            for pg in host.config.network.portgroup:
                                if pg.spec.name == network.name:
                                    vlan_id = pg.spec.vlanId
                                    if vlan_id and vlan_id != 0:
                                        port_groups[network.name] = vlan_id

        logger.info(f"Found {len(port_groups)} port groups with VLANs in vSphere")
        return port_groups

    def _get_vlan_from_dvpg(self, pg) -> int:
        """Extract VLAN ID from distributed port group"""
        try:
            config = pg.config
            vlan_config = config.defaultPortConfig.vlan

            # Handle different VLAN types
            if isinstance(vlan_config, vim.dvs.VmwareDistributedVirtualSwitch.VlanIdSpec):
                return vlan_config.vlanId
            elif isinstance(vlan_config, vim.dvs.VmwareDistributedVirtualSwitch.TrunkVlanSpec):
                # Skip trunk ports for now (could return list of VLANs)
                logger.debug(f"Skipping trunk port group: {pg.name}")
                return None
            elif isinstance(vlan_config, vim.dvs.VmwareDistributedVirtualSwitch.PvlanSpec):
                return vlan_config.pvlanId
        except AttributeError:
            pass
        return None

    def _get_all_hosts(self, folder):
        """Recursively get all hosts from folder"""
        hosts = []
        for entity in folder.childEntity:
            if isinstance(entity, vim.ComputeResource):
                hosts.extend(entity.host)
            elif isinstance(entity, vim.Folder):
                hosts.extend(self._get_all_hosts(entity))
        return hosts


class ProxmoxClient:
    """Handle Proxmox connections and VLAN configuration"""

    def __init__(self, host: str, user: str, password: str, verify_ssl: bool = False):
        self.host = host
        self.user = user
        self.password = password
        self.verify_ssl = verify_ssl
        self.api = None

    def connect(self):
        """Connect to Proxmox API"""
        try:
            self.api = ProxmoxAPI(
                self.host,
                user=self.user,
                password=self.password,
                verify_ssl=self.verify_ssl
            )
            logger.info(f"Connected to Proxmox: {self.host}")
        except Exception as e:
            logger.error(f"Failed to connect to Proxmox {self.host}: {e}")
            raise

    def get_nodes(self) -> List[str]:
        """Get list of Proxmox nodes"""
        nodes = []
        for node in self.api.nodes.get():
            nodes.append(node['node'])
        return nodes

    def get_existing_vlans(self, node: str, bridge: str = 'vmbr0') -> Set[int]:
        """
        Get existing VLAN interfaces on a bridge
        Returns: Set of VLAN IDs
        """
        vlans = set()
        try:
            interfaces = self.api.nodes(node).network.get()
            for iface in interfaces:
                iface_name = iface.get('iface', '')
                # Match vmbr0.100 format
                if iface_name.startswith(f"{bridge}."):
                    try:
                        vlan_id = int(iface_name.split('.')[1])
                        vlans.add(vlan_id)
                    except (IndexError, ValueError):
                        pass
        except Exception as e:
            logger.error(f"Failed to get VLANs from {node}: {e}")

        return vlans

    def create_vlan(self, node: str, vlan_id: int, bridge: str = 'vmbr0',
                    autostart: bool = True, comment: str = None) -> bool:
        """
        Create a VLAN interface on Proxmox node
        """
        iface_name = f"{bridge}.{vlan_id}"

        try:
            params = {
                'iface': iface_name,
                'type': 'vlan',
                'autostart': 1 if autostart else 0,
            }

            if comment:
                params['comments'] = comment

            self.api.nodes(node).network.post(**params)
            logger.info(f"Created VLAN interface {iface_name} on {node}")
            return True
        except Exception as e:
            logger.error(f"Failed to create VLAN {iface_name} on {node}: {e}")
            return False

    def apply_network_config(self, node: str) -> bool:
        """Apply pending network configuration changes"""
        try:
            self.api.nodes(node).network.put()
            logger.info(f"Applied network configuration on {node}")
            return True
        except Exception as e:
            logger.error(f"Failed to apply network config on {node}: {e}")
            return False


class NetworkSync:
    """Orchestrate the sync from vSphere to Proxmox"""

    def __init__(self, config: dict):
        self.config = config
        self.vsphere = None
        self.proxmox_clients = []

    def setup_connections(self):
        """Establish all connections"""
        # Connect to vSphere
        vsphere_config = self.config['vsphere']
        self.vsphere = vSphereClient(
            host=vsphere_config['host'],
            user=vsphere_config['user'],
            password=vsphere_config['password'],
            verify_ssl=vsphere_config.get('verify_ssl', False)
        )
        self.vsphere.connect()

        # Connect to all Proxmox servers
        for pve_config in self.config['proxmox_servers']:
            pve_client = ProxmoxClient(
                host=pve_config['host'],
                user=pve_config['user'],
                password=pve_config['password'],
                verify_ssl=pve_config.get('verify_ssl', False)
            )
            pve_client.connect()
            self.proxmox_clients.append(pve_client)

    def sync(self, dry_run: bool = False):
        """
        Perform the sync operation
        """
        # Get all port groups from vSphere
        port_groups = self.vsphere.get_port_groups()

        if not port_groups:
            logger.warning("No port groups found in vSphere")
            return

        logger.info(f"Port groups to sync: {port_groups}")

        bridge = self.config.get('bridge', 'vmbr0')
        auto_apply = self.config.get('auto_apply', False)

        # Sync to each Proxmox server
        for pve_client in self.proxmox_clients:
            logger.info(f"Syncing to Proxmox server: {pve_client.host}")

            nodes = pve_client.get_nodes()
            for node in nodes:
                logger.info(f"Processing node: {node}")

                # Get existing VLANs
                existing_vlans = pve_client.get_existing_vlans(node, bridge)
                logger.info(f"Existing VLANs on {node}: {existing_vlans}")

                # Determine which VLANs to create
                vlans_to_create = set(port_groups.values()) - existing_vlans

                if not vlans_to_create:
                    logger.info(f"No new VLANs to create on {node}")
                    continue

                logger.info(f"VLANs to create on {node}: {vlans_to_create}")

                if dry_run:
                    logger.info(f"[DRY RUN] Would create VLANs: {vlans_to_create}")
                    continue

                # Create missing VLANs
                changes_made = False
                for vlan_id in vlans_to_create:
                    # Find port group name for comment
                    pg_name = next((name for name, vid in port_groups.items() if vid == vlan_id), None)
                    comment = f"Synced from vSphere: {pg_name}" if pg_name else "Synced from vSphere"

                    success = pve_client.create_vlan(
                        node=node,
                        vlan_id=vlan_id,
                        bridge=bridge,
                        comment=comment
                    )
                    if success:
                        changes_made = True

                # Apply configuration if changes were made
                if changes_made and auto_apply:
                    pve_client.apply_network_config(node)
                elif changes_made:
                    logger.warning(f"Changes made to {node} but auto_apply is disabled. "
                                 f"Run network configuration apply manually.")


def load_config(config_file: str) -> dict:
    """Load configuration from YAML file"""
    try:
        with open(config_file, 'r') as f:
            return yaml.safe_load(f)
    except Exception as e:
        logger.error(f"Failed to load config file {config_file}: {e}")
        sys.exit(1)


def main():
    import argparse

    parser = argparse.ArgumentParser(
        description='Sync vSphere port groups to Proxmox VLANs'
    )
    parser.add_argument(
        '-c', '--config',
        default='config.yaml',
        help='Configuration file (default: config.yaml)'
    )
    parser.add_argument(
        '--dry-run',
        action='store_true',
        help='Show what would be changed without making changes'
    )
    parser.add_argument(
        '-v', '--verbose',
        action='store_true',
        help='Enable verbose logging'
    )

    args = parser.parse_args()

    if args.verbose:
        logging.getLogger().setLevel(logging.DEBUG)

    # Load configuration
    config = load_config(args.config)

    # Run sync
    sync = NetworkSync(config)
    sync.setup_connections()
    sync.sync(dry_run=args.dry_run)

    logger.info("Sync completed")


if __name__ == '__main__':
    main()

# vSphere to Proxmox Network Sync

One-way sync of vSphere port groups to Proxmox VLAN interfaces across multiple Proxmox servers.

## Features

- Discovers all vSphere port groups with VLAN IDs (both standard and distributed switches)
- Creates corresponding VLAN interfaces on Proxmox vmbr0 bridge
- Supports multiple Proxmox target servers
- Dry-run mode for testing
- Optional auto-apply of network configuration

## Requirements

- Python 3.7+
- vSphere/vCenter with read access
- Proxmox VE 6.x/7.x/8.x with API access

## Installation

```bash
pip install -r requirements.txt
```

## Configuration

1. Copy the example config:
```bash
cp config.yaml.example config.yaml
```

2. Edit `config.yaml` with your credentials:
```yaml
vsphere:
  host: vcenter.example.com
  user: administrator@vsphere.local
  password: your_password

proxmox_servers:
  - host: proxmox1.example.com
    user: root@pam
    password: your_password
```

## Usage

### Dry run (recommended first):
```bash
python vsphere2proxmox.py --dry-run
```

### Apply changes:
```bash
python vsphere2proxmox.py
```

### With verbose logging:
```bash
python vsphere2proxmox.py -v
```

### Custom config file:
```bash
python vsphere2proxmox.py -c /path/to/config.yaml
```

## How it Works

1. Connects to vSphere and discovers all port groups with VLAN IDs
2. Connects to each Proxmox server specified in config
3. For each Proxmox node, checks existing VLAN interfaces on vmbr0
4. Creates missing VLAN interfaces (e.g., vmbr0.100 for VLAN 100)
5. Optionally applies network configuration (if `auto_apply: true`)

## Important Notes

- **One-way sync only**: vSphere → Proxmox (doesn't remove VLANs from Proxmox)
- **Network interruption**: If `auto_apply: true`, applying network config may cause brief connectivity loss
- **Manual apply**: If `auto_apply: false`, you must apply changes manually in Proxmox UI or via CLI
- **Trunk ports**: Trunk port groups (multiple VLANs) are currently skipped

## Security

- Store `config.yaml` securely (contains passwords)
- Consider using environment variables or secrets management
- Enable SSL verification in production environments

## Troubleshooting

- Use `--dry-run` to preview changes
- Use `-v` for verbose logging
- Check vSphere/Proxmox connectivity and credentials
- Ensure API access is enabled on Proxmox

# Shared Minecraft server scripts

The scripts here are shared by the legacy run.sh servers (`legacy/`) and the Docker
servers (`docker/`): mod sync, the DNS updater and the git filter that keeps secrets in
`server.properties` out of git (`secret-filter.sh`, see the main README). The run.sh launch and backup
scripts are in `legacy/scripts/` (see [legacy/README.md](../legacy/README.md)).

## Shared DNS updater

The DNS updater is independent of both server processes and should run once.
It checks the public IPv4 address, stores the last successfully updated address
under `~/.local/state/minecraft-servers/`, and calls the provider only when that
address changes.

1. Copy `scripts/dns.env.example` to `~/.config/minecraft-servers/dns.env`.
2. Set `DNS_UPDATE_URL` to the private FreeDNS update URL from the existing
   updater configuration. Keep the value quoted and do not commit this file.
3. Keep it readable only by you, and run it in the background, now and every time the PC
   starts:

   ```sh
   chmod 600 ~/.config/minecraft-servers/dns.env
   ./docker.sh dns --install-service
   ```

`./docker.sh dns` alone runs it in the terminal instead; while the service runs, it only
says so. `./docker.sh dns --remove-service` stops the service and removes it.

It is a systemd user service, made from `scripts/systemd/minecraft-dns-updater.service`
with this folder's path filled in. If you move this folder, remove it and install it
again. Check its output with `systemctl --user status minecraft-dns-updater.service` and
`journalctl --user -u minecraft-dns-updater.service`. Installing it also turns on systemd
lingering for your account, so it runs without you logging in.

## Mod sync

`./scripts/sync-mods.py emily` updates a server's mods and configs from its client
profile. It finds servers by their `server.conf` NAME, in `legacy/*/` and
`docker/servers/*/`; names must be unique. For the Docker servers (`./docker.sh
emily-server sync`, or `sync-mods.py emily-server`) it works on their `data/` folder
and puts its before-sync copy of mods/ and config/ in their `backups/` folder. The profile
can be Modrinth, CurseForge or any launcher folder with `mods/` and `config/`:

- `PROFILE_DIR` in `server.conf` is the full path to the profile folder.
- `SYNC_EXCLUDE=(...)` lists mods never to copy, matched against mod ID and file name.
  Client-only mods are skipped automatically: those whose own metadata says so (Fabric's
  `environment`, or a (Neo)Forge mod needing Minecraft on the client side only), and
  those Modrinth marks as not running on servers. For that, the checksums of the
  profile's mod files are looked up on Modrinth (nothing else is sent); it works for
  CurseForge profiles too, since most mods are on both. If Modrinth can't be reached, the
  plan says so and only the metadata is used. The exclude list catches the rest.
- `SYNC_CONFIG_SKIP=(...)` lists config files or folders (relative to `config/`,
  wildcards allowed) never to overwrite.

It prints the whole plan first (downgrades flagged at the top), then asks one yes/no.
`--dry-run` only prints the plan. It refuses to run while that server is running,
backs up the current `mods/` and `config/` to `backups/mods-config_<date>/` before
changing anything, never deletes anything that exists only on the server, and
rewrites `mods.txt`.

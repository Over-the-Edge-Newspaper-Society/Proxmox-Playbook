# Vancouver WireGuard relay

Remote devices connect to `193.108.58.175:51821/udp`, the public endpoint of the
INET.WS Vancouver VPS (`otewgvan`). Their WireGuard sessions terminate on the
Dream Machine Pro Max. A separate WireGuard tunnel carries their packets between
the VPS and the gateway.

| Connection | Initiator | Destination | UniFi setting |
| --- | --- | --- | --- |
| Gateway-to-VPS transport | Dream Machine, via WAN1 | VPS `eth0`, UDP `51820` | Settings → VPN → VPN Client → **VPS-Vancouver-Pilot** |
| Remote access | Phone or laptop with its own profile | VPS UDP `51821`, forwarded to the Dream Machine | Settings → VPN → VPN Server → **WireGuard Server**, port `51821`, **Alternate Address for Clients** set to `193.108.58.175` |

On the transport tunnel, the VPS interface `ote-van` is `10.99.1.1/30` and the
gateway is `10.99.1.2/30`. The VPS peer's AllowedIPs is `10.99.1.2/32`.
UniFi assigns remote-access clients addresses from `192.168.3.0/24`.

## How the VPS forwards traffic

The Linux guest on `otewgvan` owns the nftables table `inet ote_van_relay`.
Its saved rules are in `/etc/wireguard/ote-van-relay.nft`. The INET.WS hardware
firewall was disabled when this setup was verified on 2026-11-23.

- **Input** drops IPv4 traffic arriving on `eth0` for UDP `51820` if the source
  differs from the gateway's allowed WAN1 address. It also drops IPv6 to that port.
- **Prerouting** translates the destination of public UDP `51821` traffic to
  `10.99.1.2:51821`. **Postrouting** translates its source to `10.99.1.1` as it
  leaves through `ote-van`, so replies return through the VPS.
- **Forward** permits this translated flow and its established return traffic.

## Recover after a WAN IP or gateway MAC change

WAN1 receives a dynamic IPv4 address. A MAC change can result in a different
lease. The VPS matches the public **source IP** on port `51820`. When that IP
changes, existing client profiles still point to the correct VPS, but their
traffic cannot reach UniFi until the transport tunnel recovers.

1. In **UniFi → Settings → Internet → Internet 1 (WAN1)**, read the current
   public IPv4 address. Check the status of **VPS-Vancouver-Pilot**. On the VPS,
   use the INET.WS client area's **Services → otewgvan → Xterm.js Console** and
   run these commands as root:

   ```sh
   wg show ote-van
   nft -a list chain inet ote_van_relay input
   grep -n 'ip saddr' /etc/wireguard/ote-van-relay.nft
   ```

   A stale handshake and an IPv4 drop rule naming the old WAN IP match this
   failure. Record the current rule handle shown after `# handle` on the
   `iifname "eth0" ip saddr != ... udp dport 51820 drop` line. Handles can change
   when rules are reloaded. If the rule already names the current WAN IP,
   investigate the handshake before editing.

2. Stage a copy of the saved rules in the same directory. In the editor,
   replace only the old IPv4 address in that input rule with the current WAN1
   address. Review the diff and check the file syntax.

   ```sh
   conf=/etc/wireguard/ote-van-relay.nft
   candidate=$(mktemp "${conf}.XXXXXX")
   cp -p -- "$conf" "$candidate"
   vi "$candidate"
   diff -u -- "$conf" "$candidate"
   nft -c -f "$candidate"
   ```

3. Once the diff shows the single intended change and the syntax check passes,
   enter the same new IPv4 address and the live handle from step 1. From the
   same shell, replace that rule in place and install the checked file.

   ```sh
   read -r -p 'Current UniFi WAN1 IPv4: ' wan_ip
   read -r -p 'IPv4 drop rule handle: ' handle
   rule="replace rule inet ote_van_relay input handle $handle iifname \"eth0\" ip saddr != $wan_ip udp dport 51820 drop"
   nft -c "$rule" && nft "$rule" && mv -- "$candidate" "$conf"
   ```

   Verify that both copies contain the new address. If the live replacement
   succeeds but the move fails, finish installing the checked file before a
   rules reload. This procedure requires no VPS reboot or key rotation.

   ```sh
   nft list chain inet ote_van_relay input
   grep -n 'ip saddr' "$conf"
   ```

## Verify recovery

1. Run `wg show ote-van` on the VPS. Look for the new WAN IP in the peer
   endpoint and a fresh **latest handshake**. The peer's source port can change.
   In UniFi, **VPS-Vancouver-Pilot** should show **Established**.
2. Turn off Wi-Fi on a phone, connect its existing WireGuard profile over
   cellular, and open an internal resource that profile is allowed to access.
   This tests the public UDP `51821` path and the remote-access VPN together.
3. If the transport is established but client access still fails, compare
   `nft list table inet ote_van_relay` before and during a new client connection.
   Check the `51821` destination translation and the forward and return counters.
   Check for an active peer on the UniFi WireGuard **server** as well.

**2026-11-23 incident.** After the gateway MAC change, WAN1 was
`142.207.49.236` while the VPS rule still allowed `142.207.49.53`. Updating the
live and saved rules produced a fresh handshake from `142.207.49.236`, and
UniFi reported **Established**. A ping to `10.99.1.2` received no replies.
Remote-client access was still unverified at the end of that check.

QORKMODEM 0.21
The Internet PPP link now accepts 1500-byte IPv4 packets, including
larger DNS answers. Option 6 checks Google DNS from the PPP address and
the macOS resolver separately. If either check fails twice, it stops and
attempts to restore routing. Confirm ordinary browsing before redialing.
The direct test requires /usr/bin/dig. No browser settings are changed.

If a previous call left your Mac offline, stop the call and wait for
cleanup. Open Restore-Route.command as your usual user before redialing.
This also reads 0.18 session records. It checks the last saved gateway,
the current route and the DHCP router. It asks before adding a missing
default or changing a matching QORKMODEM PPP default. Other defaults
are left alone. Static networks need manual review. Option 6 performs
this check after cleanup. Route verification does not test Internet access.

Open QORKMODEM.command for the seven-option menu.
Choose 6 for native PPP or use Connect-56K.command directly.

56K INTERNET VIA NATIVE PPP FOR macOS
Double-click Connect-56K.command or choose option 6 in QORKMODEM.command.
Keep Wi-Fi or Ethernet connected. Restore any browser proxy settings
changed for the previous version. This launcher uses no SOCKS server.
Option 3 is a separate legacy mode.

Read the requirements below before dialing. The launcher can build
D-Modem and compiles bundled libslirp 4.9.8 into dTinHub before dialing. Use your regular account.
Review the prompt before authorizing PPP. The trial can temporarily
interrupt other apps by changing the IPv4 default route. Save work first.

Wait for the native web connection active message before browsing.
Public IPv4 TCP and UDP on all ports and ICMP echo are supported. IPv6 may still use
your ordinary network. There is no session timer. Press Ctrl+C to disconnect. Keep Terminal open until cleanup finishes and check its messages.
If Apple makes PPP primary, the HTTP check binds to 192.0.2.2 and then
checks a second, ordinary TCP connection for correct source selection.
If Apple retains the original route, the existing host-route test runs
before any manual primary route trial. Neither path guarantees success.

STRICT REQUIREMENTS (macOS only)
--------------------------------
* Real Mac (Big Sur+). Will not run on Linux or in this sandbox.
* D-Modem engine built (QORKMODEM.command build).
* Extract the whole folder. No separate libslirp.a or Meson is required.
* Apple Command Line Tools, GLib and pkg-config for the first gateway build.
  If missing, use the command for your installed package manager:
    MacPorts: sudo port install glib2 pkgconfig
    Homebrew: brew install glib pkgconf
  Retry option 6. QORKMODEM itself runs as your regular user.
* /etc/ppp/options present; authorized sudo for pppd.
* No active system proxy; no existing 192.0.2.2 PPP interface.


0.18 Google Public DNS
Option 6 and Connect-56K.command offer 8.8.8.8 as the PPP DNS server.
Google may receive DNS queries from the Mac during this session.
No permanent network preferences are edited. The initial example.com
lookup still needs a working connection before PPP starts.
Look for "PPP negotiated DNS: 8.8.8.8", then the direct DNS test and
the macOS lookup for www.google.com. Firefox can use a separate resolver.
The session stays active after both checks pass.

0.17 Continuous native PPP
Option 6 and Connect-56K.command stay connected until Ctrl+C or a failure.
Keep Terminal open. macOS may request authorization again when disconnecting
after a long session. Check the restored route before closing Terminal.
QORKMODEM does not continually refresh administrator authorization.
Setup, proof and cleanup still have timeouts. The session ends if the
physical uplink, PPP or route is lost. Keep Wi-Fi or Ethernet connected.
The gateway can restart twice per call. Reload stalled pages after a
restart because existing TCP connections cannot migrate. If it fails
again, copy the dTinHub messages and the last lines of dtinhub.log
from the session directory printed at startup.

0.21 Native Internet forwarding (option 6)
The web-only port list has been removed from both gateway layers. Public
IPv4 TCP and UDP, including QUIC, and ICMP echo can use the link.
Background apps can consume part of the 56K connection. Google DNS is
still offered over PPP. Option 3 is the separate legacy web bridge.
To check the PPP source while connected, open another Terminal and run:
  ping -c 4 -S 192.0.2.2 8.8.8.8
Some networks or hosts do not answer ICMP. Also check web access with:
  curl -4 --max-time 45 -I https://example.com/
The gateway is still IPv4 NAT. It does not provide incoming port forwards,
raw protocol forwarding or access to private destinations. Fragmented
packets, unexpected PPP addresses, TCP urgent data and malformed headers
are still rejected. Keep the Terminal open and use Ctrl+C to disconnect.

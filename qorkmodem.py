#!/usr/bin/env python3
"""QORKMODEM: one-Mac digital modem laboratory and opt-in web bridge."""
import argparse
import asyncio
import grp
import hashlib
import ipaddress
import json
import os
from pathlib import Path
import re
import signal
import socket
import stat
import struct
import subprocess
import sys
import tempfile
import termios
import time
import tty

VERSION = "0.21"
BASE = Path.home() / "Library" / "Application Support" / "QORKMODEM"
DEFAULT_ENGINE = Path.home() / "qorkmodem-engine" / "build" / "dmodemd" / "dmodemd"
PTY_RE = re.compile(r"(?:TTY is\s+|->\s*)['\"]?(/dev/(?:pts/\d+|ttys[0-9A-Za-z]+|tty[pqrs][0-9a-zA-Z]+))")
CONNECT_RE = re.compile(r"^CONNECT(?:\s|$)", re.I)
ERR_RE = re.compile(r"^(?:ERROR|NO CARRIER|NO DIALTONE|BUSY|NO ANSWER|FAILED)(?:\s|$)", re.I)


class AsyncTTY:
    def __init__(self, path):
        self.path = path
        self.fd = os.open(path, os.O_RDWR | os.O_NOCTTY | os.O_NONBLOCK)
        self.buf = bytearray()
        self.responses = []
        try:
            tty.setraw(self.fd)
            attrs = termios.tcgetattr(self.fd)
            attrs[4] = attrs[5] = termios.B115200
            termios.tcsetattr(self.fd, termios.TCSANOW, attrs)
        except BaseException:
            os.close(self.fd)
            raise

    async def ready(self, write=False):
        loop = asyncio.get_running_loop()
        future = loop.create_future()
        def wake():
            if not future.done():
                future.set_result(None)
        add = loop.add_writer if write else loop.add_reader
        remove = loop.remove_writer if write else loop.remove_reader
        add(self.fd, wake)
        try:
            await future
        finally:
            remove(self.fd)

    async def chunk(self):
        while True:
            await self.ready()
            try:
                data = os.read(self.fd, 4096)
            except BlockingIOError:
                continue
            if not data:
                raise EOFError("modem PTY closed")
            return data

    async def write(self, data):
        view = memoryview(data)
        while view:
            try:
                n = os.write(self.fd, view)
                view = view[n:]
            except BlockingIOError:
                await self.ready(write=True)

    async def exact(self, count):
        while len(self.buf) < count:
            self.buf.extend(await self.chunk())
        result = bytes(self.buf[:count])
        del self.buf[:count]
        return result

    async def line(self):
        while True:
            # Hayes result lines can be CR, LF or CRLF; consume separators.
            while self.buf and self.buf[0] in (10, 13):
                del self.buf[0]
            for i, v in enumerate(self.buf):
                if v in (10, 13):
                    raw = bytes(self.buf[:i])
                    del self.buf[:i+1]
                    while self.buf and self.buf[0] in (10, 13):
                        del self.buf[0]
                    return raw.decode("ascii", "replace").strip()
            if len(self.buf) > 65536:
                raise RuntimeError("oversized modem response")
            self.buf.extend(await self.chunk())

    async def result(self, want):
        while True:
            line = await self.line()
            if line:
                self.responses.append(line)
                print(f"[{self.path}] {line}", flush=True)
            if want(line):
                return line
            if ERR_RE.match(line):
                raise RuntimeError(f"modem returned {line}")

    async def command(self, command, timeout=8, optional=False):
        print(f"[{self.path}] > {command}", flush=True)
        await self.write(command.encode("ascii") + b"\r")
        try:
            return await asyncio.wait_for(self.result(lambda s: s.upper()=="OK"), timeout)
        except RuntimeError:
            if optional:
                return None
            raise

    def close(self):
        os.close(self.fd)


class Modem:
    def __init__(self, engine, name, port, answer, session, protocol):
        self.engine = engine
        self.name = name
        self.logpath = session / (name+".log")
        self.work = session / name
        self.work.mkdir(mode=0o700)
        self.proc = None
        self.serial = None
        self.port = port
        self.answer = answer
        self.protocol = protocol

    async def start(self, watchdog=None, audio_fd=None):
        env = dict(os.environ)
        guard = os.environ.get("QORKMODEM_SCHED_GUARD")
        if sys.platform=="darwin":
            if not guard or not Path(guard).is_file():
                raise RuntimeError("Scheduling guard missing. Start QORKMODEM.command.")
            env["DYLD_INSERT_LIBRARIES"] = guard + (":"+env["DYLD_INSERT_LIBRARIES"] if env.get("DYLD_INSERT_LIBRARIES") else "")
        if audio_fd is not None:
            env["QORKMODEM_AUDIO_FD"]=str(audio_fd)
        else:
            env.pop("QORKMODEM_AUDIO_FD",None)
        # No registrations, external SIP recipients or hardware phone calls.
        env.update(SIP_LOGIN="anonymous", SIP_PORT=str(self.port),
                   SIP_LISTEN_ADDR="127.0.0.1", SIP_ACCEPT_FROM="127.0.0.1",
                   SIP_L16="no", SIP_V150="no", DMODEM_NVRAM="none",
                   SIP_RED="no", SIP_NSE="no")
        # V.91 K=36 gives (36+6)*8000/6 = 56000 actual PCM bit/s.
        if self.protocol == "v91":
            env["DSP_V91_K"] = "36"
        else:
            env.pop("DSP_V91_K", None)
        args = [str(self.engine), "-g", grp.getgrgid(os.getgid()).gr_name,
                "-p", "0600", "-d", "3"]
        # The upstream engine advertises a normal-priority flag; retain
        # the process-local guard as a second defense on compatible builds.
        try:
            help_result=subprocess.run([str(self.engine),"--help"],env=env,
                stdout=subprocess.PIPE,stderr=subprocess.STDOUT,timeout=5)
            if b"--nortpriority" in help_result.stdout:
                args.append("-n")
        except (OSError,subprocess.TimeoutExpired):
            pass
        if self.answer:
            args.append("-L")
        args.append(self.name)
        with self.logpath.open("wb") as log:
            self.proc = subprocess.Popen(args, cwd=self.work, env=env,
                stdin=subprocess.DEVNULL, stdout=log, stderr=subprocess.STDOUT,
                start_new_session=True,pass_fds=(() if audio_fd is None else (audio_fd,)))
        if watchdog is not None:
            watchdog.register(self.proc.pid)
        deadline = time.monotonic()+30
        while time.monotonic() < deadline:
            text = self.logpath.read_text(errors="replace")
            if self.proc.poll() is not None or "cannot start the SIP user agent" in text or "Address already in use" in text:
                raise RuntimeError(f"{self.name}: SIP/engine startup failed. See {self.logpath}")
            if sys.platform=="darwin" and "QORK_SCHED_GUARD: active" not in text:
                await asyncio.sleep(.2)
                continue
            for match in PTY_RE.finditer(text):
                path = match.group(1)
                try:
                    if stat.S_ISCHR(os.stat(path).st_mode):
                        self.serial = AsyncTTY(path)
                        # The PTY is announced before SIP initialization completes.
                        await asyncio.sleep(.8)
                        text=self.logpath.read_text(errors="replace")
                        if self.proc.poll() is not None or "cannot start the SIP user agent" in text or "Address already in use" in text:
                            raise RuntimeError(f"{self.name}: SIP/engine startup failed. See {self.logpath}")
                        if sys.platform=="darwin":
                            if "realtime scheduling: Mach's time constraint policy" in text and "QORK_SCHED_GUARD: refused Mach realtime request" not in text:
                                raise RuntimeError(f"{self.name}: realtime scheduling request was not confirmed blocked; stopping. See {self.logpath}")
                            print("AZZURRO: normal-scheduling guard loaded.",flush=True)
                        print(f"{self.name}: {path}", flush=True)
                        return
                except OSError:
                    pass
            if self.proc.poll() is not None:
                raise RuntimeError(f"{self.name} exited ({self.proc.returncode}). See {self.logpath}")
            await asyncio.sleep(.2)
        raise RuntimeError(f"No usable guarded PTY from {self.name}. See {self.logpath}. "
                           "The upstream macOS port may need a fix.")

    def close(self):
        try:
            if self.serial:
                self.serial.close()
                self.serial = None
        finally:
            if self.proc and self.proc.poll() is None:
                self.proc.terminate()
                try:
                    self.proc.wait(2)
                except subprocess.TimeoutExpired:
                    self.proc.kill()
                    try:
                        self.proc.wait(2)
                    except subprocess.TimeoutExpired:
                        print(f"ROSSO: modem {self.proc.pid} has not exited; watchdog will retry.",flush=True)



async def exchange(a, b, n=65536):
    # Fixed prefix prevents mistaking text result banners for binary data.
    # Pseudorandom bytes exercise every octet with no artificial rate shaping.
    data_a = b"QORKTEST-A\0" + os.urandom(n)
    data_b = b"QORKTEST-B\0" + os.urandom(n)
    start = time.monotonic()
    async def read_packet(tty, prefix, data):
        # Drain ONLY trailing result-line CR/LF before first binary frame.
        lead = await tty.exact(1)
        for _ in range(8):
            if lead not in (b"\r", b"\n"):
                break
            lead = await tty.exact(1)
        got = lead + await tty.exact(len(data)-1)
        if got != data:
            raise RuntimeError(f"{prefix} binary data failed integrity check")
        return hashlib.sha256(got).hexdigest()[:12]
    hashes = await asyncio.wait_for(asyncio.gather(
        a.write(data_a), b.write(data_b),
        read_packet(a, "B->A", data_b), read_packet(b, "A->B", data_a)), timeout=90)
    dt = time.monotonic()-start
    print(f"AZZURRO: {n} random bytes verified in EACH direction; SHA256 {hashes[2]}, {hashes[3]}")
    print(f"Elapsed {dt:.2f}s. This is a payload test, not a guaranteed line-rate measurement.")


# Multiplexed web traffic across the verified modem's transparent octet stream.
# Every DATA frame consumes credit and is acked only after writing its socket.
OPEN, OK, ERR, DATA, ACK, FIN, CLOSE = range(1, 8)
HEADER = struct.Struct("!BII")
CHUNK = 1024
CREDITS = 4
MAX_STREAMS = 12


class Stream:
    def __init__(self, mux, ident):
        self.mux = mux
        self.ident = ident
        self.reader = self.writer = None
        self.queue = asyncio.Queue(maxsize=CREDITS+2)
        self.credit = asyncio.Semaphore(CREDITS)
        self.ready = asyncio.get_running_loop().create_future()
        self.tasks = []
        self.sent_fin = self.got_fin = self.closed = False

    def run(self, reader, writer):
        self.reader, self.writer = reader, writer
        self.tasks.extend([asyncio.create_task(self.outgoing()), asyncio.create_task(self.incoming())])

    async def outgoing(self):
        try:
            while True:
                await self.credit.acquire()
                data = await self.reader.read(CHUNK)
                if not data:
                    await self.mux.frame(FIN, self.ident)
                    self.sent_fin = True
                    await self.finish_if_done()
                    return
                await self.mux.frame(DATA, self.ident, data)
        except asyncio.CancelledError:
            raise
        except Exception:
            await self.stop(tell=True)

    async def incoming(self):
        try:
            while True:
                data = await self.queue.get()
                if data is None:
                    self.got_fin = True
                    if self.writer.can_write_eof():
                        self.writer.write_eof()
                        await self.writer.drain()
                    await self.finish_if_done()
                    return
                self.writer.write(data)
                await self.writer.drain()
                await self.mux.frame(ACK, self.ident)
        except asyncio.CancelledError:
            raise
        except Exception:
            await self.stop(tell=True)

    async def finish_if_done(self):
        if self.sent_fin and self.got_fin:
            await self.stop(tell=False)

    async def stop(self, tell):
        if self.closed:
            return
        self.closed = True
        self.mux.streams.pop(self.ident, None)
        if not self.ready.done():
            self.ready.set_result(False)
        current = asyncio.current_task()
        for task in self.tasks:
            if task != current and not task.done():
                task.cancel()
        if self.writer:
            self.writer.close()
        if tell:
            try:
                await self.mux.frame(CLOSE, self.ident)
            except Exception:
                pass


async def public_web_connect(host, port):
    if port not in (80, 443):
        raise ValueError("QORKMODEM web bridge supports TCP 80 and 443 only.")
    # Resolve through the user's existing macOS DNS. Do not reach local/private
    # destinations through a general-purpose internet bridge.
    loop = asyncio.get_running_loop()
    infos = await loop.getaddrinfo(host, port, type=socket.SOCK_STREAM)
    for af, _, _, _, addr in infos:
        ip = ipaddress.ip_address(addr[0].split("%")[0])
        if not ip.is_global:
            continue
        try:
            return await asyncio.wait_for(asyncio.open_connection(
                addr[0], port, family=af), 12)
        except (OSError, asyncio.TimeoutError):
            continue
    raise OSError("No reachable public web address")


class Mux:
    def __init__(self, line, answering=False, connect=public_web_connect):
        self.line = line
        self.answering = answering
        self.connect = connect
        self.streams = {}
        self.lock = asyncio.Lock()
        self.nextid = 1

    async def frame(self, kind, ident, data=b""):
        if len(data)>4096:
            raise ValueError("frame too large")
        async with self.lock:
            await self.line.write(HEADER.pack(kind, ident, len(data))+data)

    async def run(self):
        try:
            while True:
                kind, ident, size = HEADER.unpack(await self.line.exact(HEADER.size))
                if kind not in range(1,8) or not ident or size > 4096:
                    raise RuntimeError("invalid modem frame or carrier lost")
                payload = await self.line.exact(size)
                stream = self.streams.get(ident)
                if kind == OPEN and self.answering:
                    if stream or len(self.streams) >= MAX_STREAMS:
                        await self.frame(ERR, ident)
                        continue
                    stream = Stream(self, ident)
                    self.streams[ident] = stream
                    stream.tasks.append(asyncio.create_task(self.open_remote(stream, payload)))
                elif stream is None:
                    continue
                elif kind in (OK, ERR):
                    if not stream.ready.done():
                        stream.ready.set_result(kind==OK)
                elif kind == ACK:
                    stream.credit.release()
                elif kind in (DATA, FIN):
                    if kind == DATA and (not payload or len(payload)>CHUNK):
                        raise RuntimeError("invalid DATA")
                    try:
                        stream.queue.put_nowait(payload if kind==DATA else None)
                    except asyncio.QueueFull:
                        await stream.stop(tell=True)
                elif kind == CLOSE:
                    await stream.stop(tell=False)
        finally:
            for stream in list(self.streams.values()):
                await stream.stop(tell=False)

    async def open_remote(self, stream, payload):
        try:
            host, port = json.loads(payload)
            if not isinstance(host, str) or not isinstance(port, int) or len(host)>255:
                raise ValueError("invalid target")
            reader, writer = await asyncio.wait_for(self.connect(host, port), 35)
            if stream.closed:
                writer.close()
                return
            await self.frame(OK, stream.ident)
            stream.run(reader, writer)
        except asyncio.CancelledError:
            raise
        except Exception as exc:
            print(f"Web connection failed: {exc}", flush=True)
            await self.frame(ERR, stream.ident)
            await stream.stop(tell=False)

    async def socks(self, reader, writer):
        stream = None
        try:
            version, count = await asyncio.wait_for(reader.readexactly(2), 10)
            methods = await reader.readexactly(count)
            if version != 5 or 0 not in methods:
                writer.write(b"\x05\xff")
                await writer.drain()
                return
            writer.write(b"\x05\x00")
            await writer.drain()
            version, cmd, reserved, atype = await reader.readexactly(4)
            if version != 5 or cmd != 1 or reserved != 0:
                raise ValueError("only SOCKS5 TCP CONNECT is supported")
            if atype == 1:
                host = socket.inet_ntop(socket.AF_INET, await reader.readexactly(4))
            elif atype == 4:
                host = socket.inet_ntop(socket.AF_INET6, await reader.readexactly(16))
            elif atype == 3:
                size = (await reader.readexactly(1))[0]
                host = (await reader.readexactly(size)).decode("idna")
            else:
                raise ValueError("invalid address")
            port = struct.unpack("!H", await reader.readexactly(2))[0]
            if len(self.streams)>=MAX_STREAMS:
                raise RuntimeError("too many modem streams")
            ident = self.nextid
            self.nextid += 1
            stream = Stream(self, ident)
            self.streams[ident] = stream
            await self.frame(OPEN, ident, json.dumps([host,port]).encode("utf-8"))
            ok = await asyncio.wait_for(stream.ready, 45)
            writer.write(b"\x05" + (b"\x00" if ok else b"\x04") + b"\x00\x01\x00\x00\x00\x00\x00\x00")
            await writer.drain()
            if not ok:
                return
            stream.run(reader, writer)
            # Stream tasks retain the client socket after this handler returns.
            return
        except Exception:
            try:
                writer.write(b"\x05\x01\x00\x01\x00\x00\x00\x00\x00\x00")
                await writer.drain()
            except Exception:
                pass
        finally:
            if stream is None or stream.writer is None:
                if stream:
                    await stream.stop(tell=True)
                writer.close()


async def check_web(listen):
    print("Checking https://example.com/ through the modem…", flush=True)
    try:
        proc = await asyncio.create_subprocess_exec(
            "/usr/bin/curl", "-q", "--silent", "--show-error", "--fail",
            "--max-time", "60", "--noproxy", "", "--proxy",
            f"socks5h://127.0.0.1:{listen}", "--output", os.devnull,
            "--write-out", "%{http_code}", "https://example.com/",
            stdout=asyncio.subprocess.PIPE)
    except OSError as exc:
        print(f"Cannot start HTTPS check: {exc}")
        return False
    try:
        status, _ = await proc.communicate()
    finally:
        if proc.returncode is None:
            try:
                proc.kill()
            except ProcessLookupError:
                pass
            await proc.wait()
    return proc.returncode == 0 and status == b"200"


async def bridge(a, b, listen, ui=None):
    client = Mux(a)
    server = Mux(b, answering=True)
    tasks = [asyncio.create_task(client.run()), asyncio.create_task(server.run())]
    socks = None
    try:
        if ui is not None:
            ui.update(.92, "Opening the web bridge…", "Preparing the local SOCKS5 listener")
        socks = await asyncio.start_server(client.socks, "127.0.0.1", listen)
        if ui is not None:
            ui.update(1.0, "Web bridge ready", "56K verified; waiting for web requests.", "connected")
        print(f"QORKMODEM SOCKS5 web bridge: 127.0.0.1:{listen}")
        print("For Firefox, set Manual proxy > SOCKS Host to 127.0.0.1, "
              f"port {listen}, SOCKS v5. Enable Proxy DNS when using SOCKS v5.")
        print("Only configured apps use this link. Keep your Mac online.")
        print("Ctrl+C stops the bridge. Remove any manually configured SOCKS proxy afterwards.")
        if await check_web(listen):
            print("Internet verified: example.com returned HTTPS 200 through the modem.", flush=True)
        else:
            print("Internet unverified. Check your Mac's connection. Bridge still listening.", flush=True)
        await asyncio.wait(tasks, return_when=asyncio.FIRST_COMPLETED)
        for task in tasks:
            if task.done():
                task.result()
    finally:
        if socks:
            socks.close()
            await socks.wait_closed()
        for task in tasks:
            task.cancel()
        await asyncio.gather(*tasks, return_exceptions=True)


def reported_rates(lines):
    """Extract *reported line rates*, not arbitrary numbers in debug output."""
    rates = []
    for line in lines:
        if CONNECT_RE.match(line) or line.upper().startswith("+MRR:"):
            rates.extend(int(x) for x in re.findall(r"\b\d+\b", line)
                         if 300 <= int(x) <= 64000)
    return rates


def validate_56k(protocol, caller, answer):
    # Detect modem-provided reports of actual modulation where available.
    for lines in (caller, answer):
        for line in lines:
            if line.upper().startswith("+MCR:"):
                mode = re.sub(r"[^A-Z0-9]", "", line.split(":", 1)[1].upper())
                if mode and mode != protocol.upper():
                    raise RuntimeError(f"Modem reports {mode}, not {protocol.upper()}; rejecting fallback.")
    # Prefer actual +MRR reports over CONNECT when extended reports exist.
    def dce_rates(lines):
        mrr = [line for line in lines if line.upper().startswith("+MRR:")]
        return reported_rates(mrr or lines)
    a, b = dce_rates(caller), dce_rates(answer)
    if protocol == "v91":
        if 56000 not in a or 56000 not in b or any(x != 56000 for x in a+b):
            raise RuntimeError(f"Expected V.91 56000/56000; reported caller {a}, answerer {b}. "
                               "Not a verified 56K link.")
    else:
        # V.90 is asymmetric: 56000 downstream, V.34 upstream <= 33600.
        # CONNECT may describe one direction or both, depending on firmware.
        if 56000 not in a+b or not a or not b or any(x<2400 or (33600<x<56000) or x>56000 for x in a+b):
            raise RuntimeError(f"Expected V.90 56000 downstream; reported caller {a}, answerer {b}. "
                               "Not a verified 56K link.")
    print(f"Modem-reported {protocol.upper()} rates: caller {a}; answerer {b}.")
    print("56K reported. Verifying actual binary traffic next.")


async def terminal_input(prompt):
    loop=asyncio.get_running_loop()
    future=loop.create_future()
    print(prompt,end="",flush=True)
    def ready():
        if future.done(): return
        try:
            line=sys.stdin.readline()
            if not line: raise EOFError
            future.set_result(line)
        except BaseException as exc:
            future.set_exception(exc)
    loop.add_reader(sys.stdin.fileno(),ready)
    try: return await future
    finally: loop.remove_reader(sys.stdin.fileno())

async def connected_menu(a, b, args, ui=None):
    while True:
        print("\n☎ QORKMODEM — CALL ACTIVE")
        print("1) Start the web bridge (keep this call)")
        print("2) Repeat data integrity test")
        print("3) Hang up / return to QORK menu")
        choice = (await terminal_input("Choose [1-3]: ")).strip()
        if choice == "1":
            await bridge(a, b, args.proxy_port, ui)
            return
        if choice == "2":
            if ui is not None:
                ui.update(.8, "Checking the modem again…", "64 KiB random bytes in each direction")
            await exchange(a, b)
            if ui is not None:
                ui.update(1.0, "56K modem connected", "Payload verified; choose the web bridge in Terminal.", "connected")
        elif choice == "3":
            return


class NegotiationError(RuntimeError):
    pass


async def run(args):
    engine = Path(args.engine).expanduser().resolve()
    if not engine.is_file() or not os.access(engine, os.X_OK):
        raise RuntimeError(f"D-Modem binary missing: {engine}\nRun QORKMODEM.command build first.")
    if os.geteuid()==0:
        raise RuntimeError("Run as your regular Mac user, not sudo.")
    sessions = BASE/"sessions"
    sessions.mkdir(parents=True, exist_ok=True, mode=0o700)
    session = Path(tempfile.mkdtemp(prefix="qork-", dir=sessions))
    print(f"Session logs: {session}")
    p = Modem(engine, "QKS"+str(os.getpid()), args.sip_port, True, session, args.protocol)
    q = Modem(engine, "QKC"+str(os.getpid()), args.sip_port+1, False, session, args.protocol)
    ui = None
    gateway = None
    watcher = None
    audio = None
    try:
        from watchdog import Watchdog
        watcher=Watchdog(session)
        if args.speaker and os.environ.get("QORKMODEM_SPEAKER"):
            from audio_monitor import SpeakerMonitor
            audio=SpeakerMonitor(session)
        elif args.speaker:
            print("GIALLO: speaker helper unavailable. Dialing silently.",flush=True)
        await p.start(watcher,audio.tap_fd(1) if audio is not None else None)
        await q.start(watcher,audio.tap_fd(0) if audio is not None else None)
        a, b = q.serial, p.serial
        for link in (a,b):
            await link.command("AT")
            await link.command("ATE0")
            await link.command("ATX3")
            await link.command("ATS2=255")
            # Text name, automode OFF: do not advertise slower fallback.
            await link.command("AT+MS=" + args.protocol.upper() + (",0,56000,56000" if args.protocol == "v91" else ",0"))
            if args.protocol == "v90":
                # Digital answerer / simulated analogue caller, on local G.711.
                await link.command("ATS117=" + ("2" if link is a else "1"))
                await link.command("ATS117?")
            await link.command("AT+MS?")
            await link.command("ATW2", optional=True)
        await b.command("ATS0=1")
        a.responses.clear()
        b.responses.clear()
        if audio is not None:
            audio.start(watcher)
        await a.write(f"ATDsip:q0rl@127.0.0.1:{args.sip_port}\r".encode())
        print(f"EEEEEEEEEEEE — negotiating {args.protocol.upper()} 56K (up to 120 seconds)")
        try:
            results = await asyncio.wait_for(asyncio.gather(a.result(CONNECT_RE.match),
                                                            b.result(CONNECT_RE.match)), 120)
            print("Modem reported:", " / ".join(results))
            validate_56k(args.protocol, a.responses, b.responses)
        except asyncio.TimeoutError as exc:
            raise NegotiationError("No 56K connection within 120 seconds") from exc
        except RuntimeError as exc:
            raise NegotiationError(str(exc)) from exc
        if audio is not None:
            audio.close()
            audio=None
        await exchange(a,b)
        print(f"Connected using {args.protocol.upper()} at a reported 56,000 bps "
              + ("in both directions." if args.protocol == "v91" else "downstream."))
        if args.mode in ("ppp","localweb"):
            from ppp_peer import serve_native_test
            if args.mode == "localweb":
                from gateway import InternetGateway
                gateway = InternetGateway(session)
                await gateway.start(watcher)
                # Use the managed native trial path that attempts real Internet
                # via dTinHub (libslirp) + Apple pppd. Requires private libslirp.
                await serve_native_test(p,q,ui,gateway=gateway,automatic=True,session=session)
            else:
                await serve_native_test(p,q,ui)
        elif args.mode=="proxy":
            await bridge(a,b,args.proxy_port,ui)
        else:
            await connected_menu(a,b,args,ui)
    finally:
        print("Hanging up; finishing cleanup…",flush=True)
        failures=[]
        for obj in (audio,gateway,q,p,watcher):
            if obj is not None:
                try: obj.close()
                except Exception as exc: failures.append(str(exc))
        if gateway is not None and gateway.gateway and gateway.upstream:
            try:
                from restore_route import verify
                verify(gateway.upstream, gateway.gateway)
            except Exception as exc:
                failures.append(f"Route check: {exc}. Check your network and run Restore-Route.command.")
        if failures:
            print("ROSSO: cleanup warnings: "+"; ".join(failures),flush=True)
        print("QORKMODEM call ended.",flush=True)


async def controlled_run(args):
    loop=asyncio.get_running_loop()
    parent=asyncio.current_task()
    stopping=False
    old={}
    def stop():
        nonlocal stopping
        if not stopping:
            stopping=True
            print("\nDisconnect requested; please wait for cleanup.",flush=True)
            parent.cancel()
    for sig in (signal.SIGINT,signal.SIGTERM,signal.SIGHUP):
        old[sig]=signal.getsignal(sig)
        loop.add_signal_handler(sig,stop)
    try:
        for attempt in range(1, 4):
            try:
                await run(args)
                return
            except NegotiationError as exc:
                if attempt == 3:
                    raise
                print(f"Dial attempt {attempt} failed ({exc}). Redialing in 2 seconds…", flush=True)
                await asyncio.sleep(2)
                from lifecycle import check_previous
                check_previous(Path(args.engine).expanduser().resolve())
    finally:
        for sig,handler in old.items():
            loop.remove_signal_handler(sig)
            signal.signal(sig,handler)

def run_once(args):
    from lifecycle import exclusive,check_previous
    try:
        with exclusive(BASE):
            check_previous(Path(args.engine).expanduser().resolve())
            if args.mode=="localweb":
                from automatic import approve, preflight
                print("Option 6 will attempt real Internet over the software modem via dTinHub.")
                print("Requires macOS, D-Modem, GLib, pkg-config (first build)")
                print("and Apple pppd. This session tests the PPP address first,")
                print("then checks normal application routing on the Apple default route.")
                if not approve():
                    print("Cancelled before dialing.")
                    return
                from gateway import InternetGateway
                asyncio.run(InternetGateway.build_helper())
                args.protocol="v91"
            asyncio.run(controlled_run(args))
    except (KeyboardInterrupt, asyncio.CancelledError):
        print("\nCall stopped by user.")
    except EOFError:
        print("\nInput ended; hanging up.")
    except asyncio.TimeoutError:
        print("GIALLO: modem operation timed out. See the session logs.", file=sys.stderr)
    except Exception as exc:
        print(f"GIALLO / QORKMODEM: {type(exc).__name__}: {exc}", file=sys.stderr)


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("mode", choices=["menu","test","proxy","ppp","localweb"], nargs="?", default="menu")
    parser.add_argument("--protocol", choices=["v90","v91"], default="v91")
    parser.add_argument("--engine", default=str(DEFAULT_ENGINE))
    parser.add_argument("--sip-port", type=int, default=5070)
    parser.add_argument("--proxy-port", type=int, default=1080)
    parser.add_argument("--silent",action="store_true",help="Mute the modem speaker by default")
    args = parser.parse_args()
    args.speaker=not args.silent
    if not 1024 <= args.sip_port < 65535 or not 1024<=args.proxy_port<=65535:
        parser.error("Choose unprivileged valid ports.")
    if args.proxy_port in (args.sip_port,args.sip_port+1):
        parser.error("The proxy and SIP ports must differ.")
    def stop(_signum, _frame):
        raise KeyboardInterrupt
    signal.signal(signal.SIGTERM, stop)
    if args.mode != "menu":
        print(f"☎ QORKMODEM {VERSION}", flush=True)
        run_once(args)
        return
    while True:
        try:
            print(f"\n☎ QORKMODEM {VERSION}")
            print("1) Dial V.90 (56K downstream, software client/server roles)")
            print("2) Connect at 56K both ways (V.91)")
            print("3) Optional legacy SOCKS5 bridge")
            print("4) Exit")
            print("5) Native PPP test (V.91; isolated link)")
            print("6) 56K Internet via native PPP (until Ctrl+C)")
            print("7) Modem speaker: "+("ON" if args.speaker else "MUTED")+" (toggle)")
            choice = input("Choose [1-7]: ").strip()
        except (EOFError, KeyboardInterrupt):
            print("\nQORKMODEM closed.")
            return
        if choice == "4":
            return
        if choice == "7":
            args.speaker=not args.speaker
            continue
        if choice not in ("1","2","3","5","6"):
            continue
        args.protocol = "v90" if choice == "1" else "v91"
        args.mode = {"3":"proxy", "5":"ppp", "6":"localweb"}.get(choice, "test")
        run_once(args)


if __name__=="__main__":
    main()

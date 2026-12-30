"""Daily encrypted TurboTears recovery copies for macOS and Windows."""
import argparse
from contextlib import closing
from datetime import date, datetime, time
import errno
import gzip
import hashlib
import json
import logging
from logging.handlers import RotatingFileHandler
import os
from pathlib import Path
import plistlib
import re
import shlex
import shutil
import sqlite3
import subprocess
import tarfile
import time as clock
import sys
import tempfile
import zlib

CONFIG = Path(__file__).with_name("backup-f1.json")
STATE = Path.home() / ".turbotears-backup"
LABEL = "ru.turbotears.backup-f1"
HIDDEN = getattr(subprocess, "CREATE_NO_WINDOW", 0)


MAX_AGE = 36 * 3600
VERIFY_PERIOD = 7 * 86400
RETRY_DELAYS = (900, 3600, 10800, 28800)
RETRYABLE = {"ssh_network", "ssh_dns", "ssh_timeout", "ssh_unavailable", "export_busy",
             "export_error", "destination_unavailable", "timeout"}


class BackupError(RuntimeError):
    """Fixed, safe category. Never include a path, server, key or an exception string."""


def classify_ssh(stderr):
    diagnostic = stderr.lower()
    for category, hints in (
        ("ssh_host_key", (b"host key verification failed", b"remote host identification has changed")),
        ("ssh_identity", (b"permission denied", b"load key", b"identity file")),
        ("ssh_dns", (b"could not resolve", b"name resolution")),
        ("ssh_timeout", (b"timed out", b"timeout")),
        ("ssh_network", (b"connection refused", b"network is unreachable", b"connection reset",
                         b"no route to host", b"connection closed", b"broken pipe")),
        ("export_busy", (b"blockingioerror",)),
        ("export_error", (b"backup export failed",)),
    ):
        if any(hint in diagnostic for hint in hints):
            return category
    return "ssh_unavailable"


def category(error):
    if isinstance(error, BackupError):
        return error.args[0]
    if isinstance(error, (subprocess.TimeoutExpired, TimeoutError)):
        return "timeout"
    if isinstance(error, subprocess.CalledProcessError):
        return "process_failed"
    if isinstance(error, PermissionError):
        return "permission_denied"
    if isinstance(error, FileNotFoundError):
        return "missing_file_or_program"
    if isinstance(error, OSError):
        return "disk_full" if error.errno == errno.ENOSPC else "io_error"
    return "configuration_error"


def check_snapshot(stream, work):
    """Read only the two expected regular files. Never unpack paths or execute archive content."""
    snapshot = work / "snapshot.db"
    info = None
    with gzip.GzipFile(fileobj=stream, mode="rb") as decoded:
        with tarfile.open(fileobj=decoded, mode="r|") as archive:
            for entry in archive:
                if entry.name not in {"backup-info.json", "f1hub/data/bot.db", "f1hub/data/bot.dump"}:
                    continue
                if not entry.isfile():
                    raise BackupError("invalid_archive")
                with archive.extractfile(entry) as member:
                    if entry.name == "backup-info.json":
                        if info is not None or not 0 < entry.size <= 65536:
                            raise BackupError("invalid_manifest")
                        info = json.load(member)
                        if not isinstance(info, dict) or info.get("format") not in (1, 2):
                            raise BackupError("invalid_manifest")
                    else:
                        dump = entry.name.endswith(".dump")
                        if snapshot.exists() or entry.size < 512:
                            raise BackupError("invalid_snapshot")
                        with snapshot.open("xb") as writer:
                            shutil.copyfileobj(member, writer)
        # Read through gzip's checksum even if tarfile stopped on an end marker.
        while decoded.read(1024 * 1024):
            pass
    if not snapshot.is_file() or info is None:
        raise BackupError("incomplete_archive")
    try:
        created = datetime.fromisoformat(info["created_utc"])
        if not created.tzinfo or not -300 <= clock.time() - created.timestamp() <= MAX_AGE:
            raise BackupError("stale_snapshot")
    except (ValueError, KeyError, TypeError, OverflowError):
        raise BackupError("invalid_manifest") from None
    with snapshot.open("rb") as header:
        if info["format"] == 2:
            if not dump or header.read(5) != b"PGDMP" or info.get("postgres_checks") != ["pg_restore"]:
                raise BackupError("invalid_snapshot")
            header.seek(0)
            if hashlib.file_digest(header, "sha256").hexdigest() != info.get("sha256"):
                raise BackupError("invalid_snapshot")
            return
        if dump or header.read(16) != b"SQLite format 3\0":
            raise BackupError("invalid_snapshot")
    with closing(sqlite3.connect(snapshot.as_uri() + "?mode=ro&immutable=1", uri=True)) as source:
        with closing(sqlite3.connect(work / "restored.db")) as restored:
            restored.execute("PRAGMA trusted_schema=OFF")
            source.backup(restored)
            if restored.execute("PRAGMA integrity_check").fetchall() != [("ok",)]:
                raise BackupError("sqlite_integrity")
            if restored.execute("PRAGMA foreign_key_check").fetchone() is not None:
                raise BackupError("sqlite_foreign_keys")


def expand(value):
    return Path(os.path.expandvars(value)).expanduser()


class Backup:
    def __init__(self, config, device):
        self.config = config.resolve()
        self.device = device
        settings = json.loads(config.read_text(encoding="utf-8-sig"))
        options = settings[device]
        self.destination = expand(options["destination"])
        self.identity = expand(options["ssh_identity"])
        self.age = str(expand(options["age"]))
        self.age_identity = expand(options["recovery_identity"]) if options.get("recovery_identity") else None
        keygen = "age-keygen.exe" if device == "windows" else "age-keygen"
        self.age_keygen = str(Path(self.age).with_name(keygen))
        self.time = time.fromisoformat(options["time"])
        self.recipient = settings["age_recipient"]
        self.server = f'{settings["user"]}@{settings["host"]}'
        if not re.fullmatch(r"[A-Za-z0-9_]+@[A-Za-z0-9.-]+", self.server):
            raise ValueError("Invalid SSH server")
        hosts = config.parent / expand(settings["known_hosts"])
        self.ssh = [
            "ssh", "-T", "-p", str(int(settings["port"])),
            "-o", "ConnectTimeout=15", "-o", "ServerAliveInterval=15",
            "-o", "ServerAliveCountMax=3", "-o", "StrictHostKeyChecking=yes",
            "-o", f'UserKnownHostsFile="{hosts.as_posix()}"',
            "-o", "GlobalKnownHostsFile=none",
        ]

    def public_key(self):
        self.identity.parent.mkdir(mode=0o700, parents=True, exist_ok=True)
        if not self.identity.exists():
            subprocess.run([
                "ssh-keygen", "-q", "-t", "ed25519", "-N", "", "-C",
                f"turbotears-backup-{self.device}", "-f", str(self.identity),
            ], check=True)
        output = subprocess.check_output(["ssh-keygen", "-y", "-f", str(self.identity)], text=True)
        return " ".join(output.split()[:2])

    def register(self):
        public = self.public_key()
        # Send only the public key during the one-time interactive root login.
        subprocess.run([
            *self.ssh, self.server,
            "/usr/local/sbin/turbotears-register-backup-key " + shlex.quote(public),
        ], check=True)
        self.destination.mkdir(parents=True, exist_ok=True)

    def init_recovery_identity(self):
        if self.age_identity is None:
            raise ValueError("Set recovery_identity in the backup configuration")
        self.age_identity.parent.mkdir(mode=0o700, parents=True, exist_ok=True)
        if not self.age_identity.exists():
            subprocess.run([self.age_keygen, "-o", str(self.age_identity)], check=True)

    def latest(self):
        if not self.destination.is_dir():
            raise BackupError("destination_unavailable")
        prefix = f"backup_f1-{self.device}-"
        candidates = sorted(self.destination.glob(prefix + "????-??-??.tar.gz.age"), reverse=True)
        for path in candidates:
            if path.is_symlink() or not path.is_file() or not path.stat().st_size:
                continue
            try:
                stamp = date.fromisoformat(path.name[len(prefix):len(prefix) + 10])
            except ValueError:
                continue
            if stamp <= date.today():
                return path
        raise BackupError("missing_backup")

    def check_age(self):
        path = self.latest()
        elapsed = clock.time() - path.stat().st_mtime
        if not -300 <= elapsed <= MAX_AGE:
            raise BackupError("stale_backup")
        logging.info("External backup age_hours=%.1f", elapsed / 3600)
        return path

    def verify_latest(self):
        path = self.check_age()
        identity = self.age_identity or STATE / "recovery.agekey"
        if not identity.is_file():
            raise BackupError("missing_recovery_identity")
        with tempfile.TemporaryDirectory(prefix="turbotears-check-") as directory:
            work = Path(directory).resolve()
            with tempfile.TemporaryFile(dir=work) as stream:
                try:
                    subprocess.run(
                        [self.age, "--decrypt", "--identity", str(identity), str(path)],
                        stdin=subprocess.DEVNULL, stdout=stream, stderr=subprocess.DEVNULL,
                        check=True, timeout=1200, creationflags=HIDDEN,
                    )
                except subprocess.CalledProcessError:
                    raise BackupError("decryption_failed") from None
                stream.seek(0)
                try:
                    check_snapshot(stream, work)
                except sqlite3.Error:
                    raise BackupError("sqlite_restore") from None
                except (tarfile.TarError, gzip.BadGzipFile, zlib.error, EOFError, ValueError):
                    raise BackupError("invalid_archive") from None
        STATE.mkdir(mode=0o700, parents=True, exist_ok=True)
        self.verification_stamp.touch()
        logging.info("Local SQLite restore check passed device=%s", self.device)

    @property
    def verification_stamp(self):
        return STATE / f"last-restore-{self.device}"

    def pull(self):
        stale_reported = False
        for attempt, delay in enumerate((*RETRY_DELAYS, None), 1):
            try:
                self._export()
                self.check_age()
            except (OSError, ValueError, RuntimeError, subprocess.SubprocessError) as error:
                reason = category(error)
                try:
                    self.check_age()
                except (BackupError, OSError) as age_error:
                    if not stale_reported:
                        report_stale(category(age_error))
                        stale_reported = True
                if delay is None or reason not in RETRYABLE:
                    raise
                logging.warning("Backup retry category=%s attempt=%d delay_seconds=%d", reason, attempt, delay)
                clock.sleep(delay)
            else:
                break
        stamp = self.verification_stamp
        if not stamp.exists() or not 0 <= clock.time() - stamp.stat().st_mtime < VERIFY_PERIOD:
            self.verify_latest()

    def _export(self):
        if not self.destination.is_dir():
            raise BackupError("destination_unavailable")
        if not re.fullmatch(r"age1[0-9a-z]+", self.recipient):
            raise ValueError("Set age_recipient in the backup configuration")
        target = self.destination / f"backup_f1-{self.device}-{date.today().isoformat()}.tar.gz.age"
        if target.is_symlink():
            raise BackupError("invalid_destination")
        if target.is_file() and target.stat().st_size:
            logging.info("Today's backup already exists: %s", target.name)
            return
        recipients = ["--recipient", self.recipient]
        if self.age_identity is not None:
            recovery_recipient = subprocess.check_output(
                [self.age_keygen, "-y", str(self.age_identity)],
                text=True, timeout=10, creationflags=HIDDEN, stderr=subprocess.DEVNULL,
            ).strip()
            recipients.extend(["--recipient", recovery_recipient])
        with tempfile.NamedTemporaryFile(
            dir=self.destination, prefix=f".backup_f1-{self.device}-", suffix=".partial", delete=False,
        ) as output, tempfile.TemporaryFile() as ssh_errors:
            temporary = Path(output.name)
            try:
                with subprocess.Popen([
                    *self.ssh, "-o", "BatchMode=yes", "-o", "IdentitiesOnly=yes",
                    "-i", str(self.identity), self.server,
                ], stdin=subprocess.DEVNULL, stdout=subprocess.PIPE, stderr=ssh_errors,
                   creationflags=HIDDEN) as transport:
                    try:
                        try:
                            subprocess.run(
                                [self.age, "--encrypt", *recipients],
                                stdin=transport.stdout, stdout=output, stderr=subprocess.DEVNULL,
                                timeout=1200, check=True, creationflags=HIDDEN,
                            )
                        except subprocess.CalledProcessError:
                            raise BackupError("encryption_failed") from None
                        transport.stdout.close()
                        if transport.wait(timeout=20):
                            ssh_errors.seek(0)
                            raise BackupError(classify_ssh(ssh_errors.read(16384)))
                    finally:
                        if transport.poll() is None:
                            transport.kill()
                output.flush()
                os.fsync(output.fileno())
                output.close()
                os.replace(temporary, target)
                logging.info("Encrypted backup saved: %s (%d bytes)", target.name, target.stat().st_size)
            finally:
                output.close()
                temporary.unlink(missing_ok=True)

    def install_mac(self):
        directory = Path.home() / "Library/LaunchAgents"
        directory.mkdir(parents=True, exist_ok=True)
        agent = directory / f"{LABEL}.plist"
        agent.write_bytes(plistlib.dumps({
            "Label": LABEL,
            "ProgramArguments": [sys.executable, str(Path(__file__).resolve()), "--config", str(self.config)],
            "StartCalendarInterval": {"Hour": self.time.hour, "Minute": self.time.minute},
            "RunAtLoad": True,
            "ProcessType": "Background",
            "StandardOutPath": str(STATE / "launchd.log"),
            "StandardErrorPath": str(STATE / "launchd.log"),
        }))
        domain = f"gui/{os.getuid()}"
        if subprocess.run(["launchctl", "print", f"{domain}/{LABEL}"],
                          stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL).returncode == 0:
            subprocess.run(["launchctl", "bootout", f"{domain}/{LABEL}"], check=True)
        subprocess.run(["launchctl", "bootstrap", domain, str(agent)], check=True)


def report_stale(reason):
    logging.error("External backup missing, unavailable or older than 36h category=%s", reason)
    # A local alert contains only fixed text, even when SSH included sensitive diagnostics.
    if sys.platform == "darwin":
        command = ["/usr/bin/osascript", "-e",
                   'display notification "Нет доступной внешней копии за 36 часов." with title "TurboTears"']
    elif sys.platform == "win32":
        command = ["msg.exe", os.environ.get("USERNAME", ""), "/TIME:60",
                   "TurboTears: external backup unavailable or older than 36 hours."]
    else:
        return
    try:
        subprocess.run(command, stdin=subprocess.DEVNULL, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL,
                       timeout=10, creationflags=HIDDEN, check=True)
    except (OSError, subprocess.SubprocessError):
        logging.warning("Local backup alert unavailable")


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("action", nargs="?", default="pull",
                        choices=("pull", "status", "verify-latest", "public-key", "register", "init-recovery", "install-mac"))
    parser.add_argument("--config", type=Path, default=CONFIG)
    parser.add_argument("--device", choices=("mac", "windows"),
                        default="windows" if sys.platform == "win32" else "mac")
    args = parser.parse_args()
    try:
        backup = Backup(args.config, args.device)
        if args.action == "public-key":
            print(backup.public_key())
        elif args.action == "register":
            backup.register()
        elif args.action == "init-recovery":
            backup.init_recovery_identity()
        elif args.action == "install-mac":
            STATE.mkdir(mode=0o700, parents=True, exist_ok=True)
            backup.install_mac()
        else:
            STATE.mkdir(mode=0o700, parents=True, exist_ok=True)
            logging.basicConfig(level=logging.INFO, format="%(asctime)s | %(message)s", handlers=[
                RotatingFileHandler(STATE / "backup.log", maxBytes=256_000, backupCount=2, encoding="utf-8")
            ])
            if args.action == "status":
                backup.check_age()
                print("External backup is within the 36-hour window.")
            elif args.action == "verify-latest":
                backup.verify_latest()
                print("SQLite restore check passed.")
            else:
                backup.pull()
    except (OSError, KeyError, TypeError, ValueError, RuntimeError, subprocess.SubprocessError) as error:
        reason = category(error)
        if args.action == "status" or (args.action == "verify-latest" and reason in
                                       {"stale_backup", "missing_backup", "destination_unavailable", "stale_snapshot"}):
            report_stale(reason)
        logging.error("Backup operation failed category=%s", reason)
        if args.action in {"status", "verify-latest"}:
            print(f"Backup check failed category={reason}", file=sys.stderr)
        return 1
    return 0


if __name__ == "__main__":
    sys.exit(main())

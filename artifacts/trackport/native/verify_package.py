"""Check that the Windows release ZIP has the required files and markers."""
from pathlib import Path
import sys
import zipfile

ROOT = Path(__file__).resolve().parent
REQUIRED = (
    "Trackport.exe",
    "README.txt",
    "START-HERE.txt",
    "source/app/proxy.js",
    "source/app/youtube.js",
    "source/app/playlist.js",
    "source/src/server.c",
)
EXE_MARKERS = (
    b"/api/youtube-search",
    b"/api/proxy-test",
    b"X-Proxy-Enabled",
    b"X-Trackport-Backup-Route",
    b"X-Trackport-Route",
    b"X-Proxy-Second-Enabled",
    b"X-Proxy-Second-Url",
    b"youtube:player_client",
    b"/api/cookies",
    b"X-Trackport-Cookies",
    b"Netscape cookies.txt",
)
SOURCE_MARKERS = {
    "source/src/server.c": (
        b"/api/youtube-search",
        b"/api/proxy-test",
        b"X-Proxy-Enabled",
        b"X-Trackport-Backup-Route",
        b"X-Proxy-Second-Enabled",
        b"youtube:player_client",
        b"/api/cookies",
        b"X-Trackport-Cookies",
        b"cookie_file_store",
    ),
    "source/src/platform.c": (
        b"youtube:player_client=%s",
        b"web_safari",
        b"cookie_file_store",
        b"--cookies",
    ),
    "source/app/proxy.js": (
        b"proxyEnabled",
        b"proxyUrl",
        b"proxyUsername",
        b"proxyPassword",
        b"localProxyBlockedDomains",
        b"proxyBackup",
        b"proxySecondEnabled",
        b"X-Proxy-Second-Enabled",
        b"X-Trackport-Cookies",
        b"/api/cookies",
    ),
    "source/app/app.js": (
        b"Retrying once",
        b"Retried once",
        b"loadSource(j, signal,",
    ),
    "source/app/transfer.js": (
        b"retryable",
        b"function once",
        b"function download",
    ),
}


def main(argv):
    archive = Path(argv[1]) if len(argv) > 1 else ROOT / "build" / "Trackport-Windows-x64.zip"
    if not archive.is_file():
        print(f"Release ZIP check failed: missing package {archive}.", file=sys.stderr)
        return 1
    try:
        with zipfile.ZipFile(archive) as bundle:
            names = set(bundle.namelist())
            missing = [name for name in REQUIRED if name not in names]
            if missing:
                print(f"Release ZIP check failed: missing entries {missing}.", file=sys.stderr)
                return 1
            corrupt = bundle.testzip()
            if corrupt:
                print(f"Release ZIP check failed: corrupt entry {corrupt}.", file=sys.stderr)
                return 1
            exe = bundle.read("Trackport.exe")
            if exe[:2] != b"MZ":
                print("Release ZIP check failed: Trackport.exe is not a Windows executable.", file=sys.stderr)
                return 1
            for marker in EXE_MARKERS:
                if marker not in exe:
                    print(
                        f"Release ZIP check failed: Trackport.exe is missing marker {marker!r}.",
                        file=sys.stderr,
                    )
                    return 1
            for path, markers in SOURCE_MARKERS.items():
                source = bundle.read(path)
                for marker in markers:
                    if marker not in source:
                        print(
                            f"Release ZIP check failed: {path} is missing marker {marker!r}.",
                            file=sys.stderr,
                        )
                        return 1
    except zipfile.BadZipFile as error:
        print(f"Release ZIP check failed: {error}.", file=sys.stderr)
        return 1
    print(f"Release ZIP check passed: {archive}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main(sys.argv))

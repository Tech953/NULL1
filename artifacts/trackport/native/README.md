# Trackport

MP3 export for Windows x64. Convert DRM-free audio to MP3 (up to 320 kbps), or copy existing MP3s byte-for-byte, and export tracks individually or as a ZIP for a phone, USB drive, or music player.

## Getting started

1. Extract this ZIP and double-click `Trackport.exe`. The app opens in your default browser. Keep the Trackport console open. If a tab does not open, copy the local address printed in the console into a current Edge, Chrome or Firefox.
2. Add one or more files on the Files tab. On Download URL, paste a direct HTTPS link to a full recording. A download offered by an artist, label or store is a suitable source.
3. To use an Apple Music or Spotify reference, choose Track link and paste a shared song link. Select Look up track, then attach the matching audio file or a direct download URL. A Spotify track URI also works. For a shortened share link, open it once and copy the full song URL from the address bar.
4. Pick a bitrate and select Render queue. Choose Listen to check an export. Save MP3 downloads one track. Save ZIP packages every ready track together. Your browser saves to its normal download folder or asks where to save.
5. Extract the exported ZIP before copying its MP3s to a USB drive, player or phone. Use End session when finished.

## Which files work?

- Downloaded, DRM-free iTunes Store purchases, recordings you made, and downloadable full audio from an artist or store can be converted. For a purchase on Windows, download it in Apple's Music app, locate the M4A on disk and add it to Trackport. Apple's instructions for redownloading purchases are at https://support.apple.com/en-us/120553.
- Apple Music and Spotify subscription offline downloads are tied to their players. A song link supplies catalog information only. Trackport needs the full audio separately — attach a DRM-free file or a direct download URL. Use the specific song link when starting from an album.
- Trackport can search YouTube for alternatives to a catalog track. The server uses `yt-dlp` for search and stream resolution; it is never used to rip Apple Music or Spotify. YouTube terms prohibit downloading; this feature exists at the user's direction for their own use. Use it only for content you have the right to download.
- A verified MPEG Layer III input is copied byte-for-byte, including its tags and artwork. The bitrate selector applies only to new encodes.
- New encodes use 44.1 kHz mono or stereo and 128, 192, 256 or 320 kbps MP3. Choose an original lossless file when available. A higher output bitrate cannot recover detail removed by an earlier encode.
- WAV, FLAC, Ogg/Opus and DRM-free AAC-LC M4A were exercised in testing. The bundled AAC-LC decoder can read common iTunes-style files even if the browser lacks an AAC decoder. Other input codecs depend on the browser.
- For new encodes, Trackport writes available title, artist, album and track fields from supported tags. Catalog values may supply the title, artist and album. New encodes omit artwork and other original tag types. Original MP3 copies keep all bytes even when a track reference gives the copy a new name.
- Files with the same output name get numbered suffixes. If the Apple catalog supplies a different duration, the row shows the discrepancy for review.

## Operating details

Designed for current Windows 10/11 x64 and a current browser. The executable includes the interface and both audio-codec components. Local file conversion works offline. Online lookups and direct HTTPS downloads use the Windows system copy of curl.exe. No sign-in, API key, Node.js, Python or FFmpeg installation is required for local files, catalog lookups or direct downloads. YouTube alternatives require `yt-dlp.exe` on PATH; if it is missing, Trackport reports that directly.

Imports are limited to 256 MiB per file. Audio is decoded in memory and one track renders at a time. Save smaller batches for long recordings or tight memory. Completed files stay in this tab until you save, remove or close them. ZIP export uses the standard non-ZIP64 format and supports batches under 4 GiB. For a phone using MTP rather than a drive letter, save to your PC, then copy with Explorer.

The server binds to an available loopback port on this computer. The app contacts a catalog only for a lookup. A direct URL is sent to its origin and redirect destinations. Downloads are staged in a temporary file which closes after the transfer. Private subscription caches, account pages and streaming playlists are unsuitable inputs.

## Proxy

Settings has a Proxy section (under Output settings): an Enable toggle (off by default), a Proxy URL field (`http://`, `https://`, `socks5://`, or `socks5h://`, with optional Username and Password), and a Test proxy button that fetches a small test URL through the proxy and reports success and latency. When the proxy is on, all network traffic — catalog lookups, YouTube search and stream resolution, audio downloads, and the proxy test — goes through it. When it is off, the app behaves exactly as before. Bad proxy settings fail closed (the request is refused instead of fetching directly). The app does not save an enabled proxy with an invalid URL, and it resets stored settings that fail validation at launch. The proxy settings are saved in the browser's local storage. When a track download fails because the connection drops, the server returns a server error, or the transfer does not finish, Trackport tries that track once more automatically and shows “First try failed. Retrying once…” in the queue. A successful retry says “Retried once”. A user stop, a bad link and other client errors are not retried. An optional second proxy (checkbox, URL, username and password) is off by default. When it is on and the first proxy fails, Trackport tries the second proxy before the direct backup route and marks the result “Second proxy used”. The second proxy is used only while the first proxy is on. The proxy test and Tor check use the first proxy only. A change to the second proxy settings clears the route memory. The Backup route checkbox is off by default: when it is on and the proxy fails or YouTube refuses a request, Trackport retries that request once without the proxy and marks the result “Backup route: direct connection”. When the proxy download of a YouTube stream fails, Trackport resolves the stream again for the direct try, because YouTube ties a stream URL to the address that asked for it. The proxy test and Tor check never use the backup route. For YouTube stream resolution, Trackport tries the `android`, `ios`, `tv` and `web_safari` yt-dlp player clients when YouTube blocks one client; a proxy or network failure stops this fallback at once. Trackport remembers the client that resolved the last stream and later tracks try it first. With the backup route on, after a direct retry works, the next four requests try the direct route first, then check the proxy again. A change to the proxy URL, the proxy credentials, or the proxy on/off switch clears this memory, so the proxy is tried first again. An optional YouTube cookies file (Choose cookies file or Remove cookies, off by default) lets YouTube requests run with a Netscape-format `cookies.txt` export from your browser when YouTube refuses a sign-in or bot check. Trackport keeps the cookies only for this session in a private temporary file and deletes it when you choose Remove cookies, end the session, or close Trackport. Cookies are used only for YouTube requests through yt-dlp, over the active proxy or backup route; the proxy test and Tor check never use them. Cookies are sign-in data: keep the file private, and export a new file if YouTube refuses again. On-device request filters are an Android-only feature; the Windows build does not include them.

## Contents

| Path | Purpose |
| --- | --- |
| `Trackport.exe` | Ready-to-run Windows x64 application (distributed in the release ZIP, not stored here) |
| `source/` | Editable application and build instructions |
| `source/app/vendor/` | Included codec source, credits and licenses |

## Building from source

Trackport embeds its interface and audio workers as compressed static resources in a native launcher. The launcher serves only the loopback interface.

**Windows x64** — Python 3.8+ and a 64-bit MinGW-w64 GCC toolchain. From the `source` directory:

```sh
python build.py --windows --cc x86_64-w64-mingw32-gcc --package
```

Outputs are `build/Trackport.exe` and `build/Trackport-Windows-x64.zip`. The ZIP contains the executable, `README.txt`, `START-HERE.txt`, and editable `source/` tree. YouTube alternatives require `yt-dlp.exe` on PATH. Run `python3 verify_package.py build/Trackport-Windows-x64.zip` to check the package files and markers.

The `Trackport release builds` workflow (`.github/workflows/release.yml`) runs on `v*` tags and manual dispatch. It runs the tests, builds the Windows ZIP and the Android test APK, creates the GitHub release, and refreshes `artifacts/trackport/public/downloads/Trackport-Windows-x64.zip` plus the web copies under `artifacts/trackport/public/` and `artifacts/trackport/index.html` on `main`.

**Linux** — a C11 compiler, Python 3.8+, curl, and a browser:

```sh
python3 build.py
./build/trackport
```

See [`source/BUILD.md`](source/BUILD.md) for the full build guide, including the TinyCC cross-compile path used for the packaged executable.

## Verification

The packaged app's shared code was built and run on Linux. Browser-driven checks used local HTTPS fixtures for both catalog APIs and direct audio downloads, covering redirects, failed and incomplete transfers, MP3 passthrough, WAV, FLAC, AAC-LC M4A, Ogg/Opus, Unicode tags, colliding filenames and ZIP integrity. All four bitrate presets, cancellation and retry were exercised, and exported MP3s were decoded independently to check duration, layout, tones and bitrate. **A native Windows launch and live provider lookups have not been tested.**

# Trackport release builds (Windows and Android)

These builds use the current shared Trackport interface and the local loopback server. Audio stays on your device. Apple Music and Spotify remain metadata-only.

## Windows x64 (test build)

- `Trackport-Windows-x64.zip`: extract the ZIP and run `Trackport.exe`. YouTube alternatives need `yt-dlp.exe` on `PATH`.
- `Trackport-Test-Installer.ps1`: optional local installer. Pass `-PackagePath` pointing at the same ZIP. It checks the package markers and installs to `%LOCALAPPDATA%\Programs\Trackport-Test`.
- The same ZIP is stored at `artifacts/trackport/public/downloads/Trackport-Windows-x64.zip` in the repository.
- The Windows executable is cross-compiled on GitHub Actions with TinyCC. A native Windows launch by the release job is not part of this workflow.

## Android (debug test APK)

- `Trackport-Android-test.apk`: debug-signed test build, not a store release. Allow install from unknown sources, then open the APK.
- On-device request filters, the Orbot/Tor option and public playlist links are Android-only.
- The APK installs `requests`, `PySocks` and the pinned `yt-dlp` package.

## YouTube and proxy notes

- When a proxy or Tor is enabled, all Trackport traffic uses it. If the proxy or Orbot is down, requests fail with an error instead of connecting directly.
- YouTube can refuse a request with a sign-in or bot check. This is more common with Tor exits and proxy server addresses. Trackport shows the refusal and suggests a new Tor circuit or turning the proxy off.
- New Backup route option (Proxy section, off by default): when the proxy fails or YouTube refuses a request, Trackport retries that request once without the proxy. The queue, playlist messages and search notices then say “Backup route: direct connection”. On Windows, the direct try resolves a failed YouTube stream again, because YouTube ties a stream URL to the address that asked for it. After a direct retry works, the next four requests try the direct route first, then check the proxy again. A change to the proxy URL, credentials, or on/off switch clears this memory, so the proxy is tried first again. The proxy test and Tor check never use the backup route. When the option is off, Trackport never connects directly while a proxy is on.
- New optional second proxy (Proxy section, off by default): when it is on and the first proxy fails, Trackport tries the second proxy before the direct backup route, and the result says “Second proxy used”. The second proxy is used only while the first proxy is on. The proxy test and Tor check use the first proxy only. A change to the second proxy settings clears the route memory.
- New automatic track retry: when a track download fails because the connection drops, the server returns a server error, or the transfer does not finish, Trackport tries that track one more time automatically and shows “First try failed. Retrying once…” in the queue. A successful retry says “Retried once”. A user stop, a bad link and other client errors are not retried.
- YouTube stream resolution now tries the `android`, `ios`, `tv` and `web_safari` yt-dlp player clients when YouTube blocks one client, and remembers the client that last worked so later tracks try it first. A proxy or network failure stops this fallback at once.
- New optional YouTube cookies file (Proxy section, off by default): choose a Netscape `cookies.txt` file exported from your browser if YouTube refuses a request with a sign-in or bot check. Trackport uses it only for YouTube requests through yt-dlp, over the active proxy or backup route. It keeps the cookies only for the session, with owner-only permissions on Android, and deletes them when you choose Remove cookies, end the session, or close Trackport on Windows. The proxy test and Tor check never use cookies. Cookies are sign-in data: keep the file private. The YouTube refusal messages now mention this option.
- Fix: the Backup route checkbox now keeps its saved value on Android after the app restarts.
- Invalid proxy or blocked-domain entries in the app are not saved. The last valid settings stay active.

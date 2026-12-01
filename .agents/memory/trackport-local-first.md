---
name: Trackport stays local-first
description: Product boundary for Trackport's audio handling and native server.
---

Trackport is a local-first product. Preserve its native loopback server and Windows build; do not move audio processing to cloud services or move audio off the user's device.

**Why:** The user identified Trackport as a real product whose users depend on its local processing and native app.

**How to apply:** Keep existing audio processing and server behavior on-device when adding artifacts or porting functionality. Only expose web UI changes that preserve the native local workflow.

Playlists: local file import plus public playlist links (Spotify, Apple Music, YouTube), with no provider OAuth or private account access. The user approved reading public playlist pages server-side through the proxy, as a separate playlist-only path; the single-track catalog allowlist stays unchanged. Apple Music and Spotify remain metadata-only.

**Why:** The user chose strict proxy rules over browser-based provider sign-in, then chose imported playlist files; later they explicitly asked for YouTube, Spotify and Apple playlist links.

**How to apply:** Parse Spotify-style CSV, Apple Music XML, or generic M3U on-device. Read public playlist links only on the on-device server, through the proxy. Do not add provider login, fetch from the browser, or retrieve Apple/Spotify audio.

"Integrated/localized proxy" on Android means on-device request filtering of Trackport's own traffic only (category + exact-domain blocks, fail closed). It is not a proxy for other apps and not a public relay, and it does not hide the user's IP. The optional external upstream proxy stays a separate setting.

**Why:** The user chose an on-device proxy for "Trackport traffic only" with both category and domain controls, after deciding on strict $0 and local-only hosting.

**How to apply:** Enforce the filters in the loopback service before every outbound hop, including redirects and stream URLs resolved by yt-dlp. Never describe the filters as anonymity.

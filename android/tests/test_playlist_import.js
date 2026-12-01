"use strict";
const assert = require("node:assert/strict"),
  fs = require("node:fs"),
  vm = require("node:vm"),
  path = require("node:path"),
  sourcePath = path.join(__dirname, "../../artifacts/trackport/native/app/playlist.js"),
  context = {
    window: {}
  };

vm.runInNewContext(fs.readFileSync(sourcePath, "utf8"), context, {
  filename: sourcePath
});
const importer = context.window.TrackportPlaylist;

const spotify = importer.parse("playlist.csv",
  "\uFEFFTrack URI,Track Name,Album Name,Artist Name(s),Duration (ms)\r\n" +
  "spotify:track:1,\"Flower, In A Hurricane\",Single,\"Justice; Tame Impala\",224877\r\n");
assert.equal(spotify.provider, "Spotify playlist file");
assert.equal(spotify.playlists[0].tracks.length, 1);
assert.equal(spotify.playlists[0].tracks[0].title, "Flower, In A Hurricane");
assert.equal(spotify.playlists[0].tracks[0].artist, "Justice; Tame Impala");
assert.equal(spotify.playlists[0].tracks[0].duration, 225);

const appleCsv = importer.parse("playlist.csv",
  "Name;Artist;Album;Time\r\nTrack One;Artist One;Album One;3:45\r\n");
assert.equal(appleCsv.playlists[0].tracks[0].duration, 225);

const m3u = importer.parse("playlist.m3u8",
  "#EXTM3U\n#EXTINF:225,Artist One - Track One\n/audio/track-one.mp3\n");
assert.equal(m3u.playlists[0].tracks[0].artist, "Artist One");
assert.equal(m3u.playlists[0].tracks[0].title, "Track One");
assert.equal(m3u.playlists[0].tracks[0].duration, 225);

assert.throws(() => importer.parse("playlist.csv", "Album,Artist\nAlbum One,Artist One\n"),
  /No track-name column/);
assert.throws(() => importer.parse("playlist.txt", "playlist"),
  /Choose a Spotify CSV/);

console.log("Playlist CSV and M3U tests passed.");

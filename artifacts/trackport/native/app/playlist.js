"use strict";
(() => {
  const MAX_FILE_BYTES = 5 * 1024 * 1024,
    MAX_TRACKS = 5000;

  function parseDuration(value, header = "") {
    const raw = String(value || "").trim();
    if (!raw) return 0;
    if (/^\d+(?:\.\d+)?$/.test(raw)) {
      const amount = Number(raw);
      return Math.round(header.includes("ms") || amount > 10000 ? amount / 1000 : amount);
    }
    const parts = raw.split(":").map(Number);
    if (parts.length < 2 || parts.length > 3 || parts.some(part => !Number.isFinite(part))) return 0;
    return Math.round(parts.reduce((total, part) => total * 60 + part, 0));
  }

  function delimiterFor(text) {
    const candidates = [",", "\t", ";"];
    let quoted = false,
      counts = Object.fromEntries(candidates.map(char => [char, 0]));
    for (let i = 0; i < text.length; i++) {
      const char = text[i];
      if (char === '"') {
        if (quoted && text[i + 1] === '"') i++;
        else quoted = !quoted;
      } else if (!quoted && (char === "\n" || char === "\r")) {
        break;
      } else if (!quoted && Object.hasOwn(counts, char)) {
        counts[char]++;
      }
    }
    return candidates.reduce((best, char) => counts[char] > counts[best] ? char : best, ",");
  }

  function parseCsv(text) {
    const source = text.replace(/^\uFEFF/, ""),
      delimiter = delimiterFor(source),
      rows = [];
    let row = [],
      field = "",
      quoted = false;
    for (let i = 0; i < source.length; i++) {
      const char = source[i];
      if (quoted) {
        if (char === '"' && source[i + 1] === '"') {
          field += '"';
          i++;
        } else if (char === '"') {
          quoted = false;
        } else {
          field += char;
        }
      } else if (char === '"' && field === "") {
        quoted = true;
      } else if (char === delimiter) {
        row.push(field);
        field = "";
      } else if (char === "\n" || char === "\r") {
        if (char === "\r" && source[i + 1] === "\n") i++;
        row.push(field);
        if (row.some(cell => cell.trim())) rows.push(row);
        row = [];
        field = "";
      } else {
        field += char;
      }
    }
    if (quoted) throw new Error("The CSV has an unfinished quoted field.");
    row.push(field);
    if (row.some(cell => cell.trim())) rows.push(row);
    if (rows.length < 2) throw new Error("The CSV does not contain any playlist tracks.");
    if (rows.length - 1 > MAX_TRACKS) {
      throw new Error("Playlist files can contain up to " + MAX_TRACKS + " tracks.");
    }

    const normalize = value => value.toLowerCase().replace(/[^a-z0-9]+/g, " ").trim(),
      headers = rows[0].map(normalize),
      column = aliases => headers.findIndex(header => aliases.includes(header)),
      titleColumn = column(["track name", "title", "song", "name", "track"]),
      artistColumn = column(["artist", "artists", "artist name", "artist names", "artist name s", "performer"]),
      albumColumn = column(["album", "album name"]),
      durationColumn = column(["duration", "duration ms", "duration milliseconds", "time", "length"]);
    if (titleColumn < 0) {
      throw new Error("No track-name column found. Use a Spotify CSV export or Apple Music playlist XML.");
    }

    const tracks = rows.slice(1).map(cells => {
      const get = index => index < 0 ? "" : String(cells[index] || "").trim();
      return {
        title: get(titleColumn),
        artist: get(artistColumn),
        album: get(albumColumn),
        duration: parseDuration(get(durationColumn), headers[durationColumn] || "")
      };
    }).filter(track => track.title);
    if (!tracks.length) throw new Error("No titled tracks were found in the CSV.");
    const spotify = headers.some(header => ["track uri", "spotify uri", "artist name s"].includes(header)),
      apple = headers.includes("kind") || (headers.includes("time") && headers.includes("track id"));
    return {
      provider: spotify ? "Spotify playlist file" : apple ? "Apple Music playlist file" : "Playlist file",
      playlists: [{
        name: "Imported playlist",
        tracks
      }]
    };
  }

  function plistValue(node) {
    const children = Array.from(node.children || []);
    switch (node.tagName) {
      case "dict": {
        const result = {};
        for (let i = 0; i < children.length;) {
          const key = children[i++];
          const value = children[i++];
          if (key?.tagName !== "key" || !value) {
            throw new Error("The Apple Music XML contains an invalid dictionary.");
          }
          result[key.textContent] = plistValue(value);
        }
        return result;
      }
      case "array":
        return children.map(plistValue);
      case "true":
        return true;
      case "false":
        return false;
      case "integer":
      case "real": {
        const amount = Number(node.textContent);
        return Number.isFinite(amount) ? amount : 0;
      }
      case "string":
      case "date":
      case "data":
        return node.textContent || "";
      default:
        return node.textContent || "";
    }
  }

  function parseAppleMusicXml(text) {
    if (typeof DOMParser !== "function") {
      throw new Error("Apple Music XML import is not supported by this browser.");
    }
    const documentNode = new DOMParser().parseFromString(text, "application/xml");
    if (documentNode.getElementsByTagName("parsererror").length) {
      throw new Error("The Apple Music XML file could not be parsed.");
    }
    const root = documentNode.documentElement,
      valueNode = Array.from(root.children || []).find(node => node.tagName !== "parsererror"),
      library = valueNode ? plistValue(valueNode) : null,
      libraryTracks = library?.Tracks;
    if (!libraryTracks || typeof libraryTracks !== "object" || Array.isArray(libraryTracks)) {
      throw new Error("No Apple Music library tracks were found in the XML file.");
    }

    const trackFor = value => ({
      title: String(value?.Name || "").trim(),
      artist: String(value?.Artist || "").trim(),
      album: String(value?.Album || "").trim(),
      duration: parseDuration(value?.["Total Time"], "ms")
    });
    const playlists = (Array.isArray(library.Playlists) ? library.Playlists : [])
      .map(playlist => {
        const tracks = (Array.isArray(playlist["Playlist Items"]) ? playlist["Playlist Items"] : [])
          .map(item => trackFor(libraryTracks[String(item["Track ID"])]))
          .filter(track => track.title);
        return {
          name: String(playlist.Name || "Apple Music playlist"),
          tracks
        };
      }).filter(playlist => playlist.tracks.length);

    if (!playlists.length) {
      const tracks = Object.values(libraryTracks).map(trackFor).filter(track => track.title);
      if (tracks.length) playlists.push({
        name: "Apple Music library",
        tracks
      });
    }
    if (!playlists.length) throw new Error("No playlist tracks were found in the Apple Music XML file.");
    if (playlists.reduce((total, playlist) => total + playlist.tracks.length, 0) > MAX_TRACKS) {
      throw new Error("Playlist files can contain up to " + MAX_TRACKS + " tracks.");
    }
    return {
      provider: "Apple Music playlist file",
      playlists
    };
  }

  function parseM3u(text) {
    const lines = text.replace(/^\uFEFF/, "").split(/\r?\n/),
      playlists = [],
      tracks = [];
    for (const line of lines) {
      const match = line.trim().match(/^#EXTINF:([+-]?\d+(?:\.\d+)?),(.*)$/i);
      if (!match) continue;
      const label = match[2].trim(),
        separator = label.indexOf(" - "),
        track = {
          title: separator > 0 ? label.slice(separator + 3).trim() : label,
          artist: separator > 0 ? label.slice(0, separator).trim() : "",
          album: "",
          duration: Number(match[1]) > 0 ? Math.round(Number(match[1])) : 0
        };
      if (track.title) tracks.push(track);
      if (tracks.length > MAX_TRACKS) {
        throw new Error("Playlist files can contain up to " + MAX_TRACKS + " tracks.");
      }
    }
    if (!tracks.length) throw new Error("No track entries were found in the M3U file.");
    playlists.push({
      name: "Imported playlist",
      tracks
    });
    return {
      provider: "Playlist file",
      playlists
    };
  }

  function parse(fileName, text) {
    if (typeof text !== "string") throw new Error("Could not read the playlist file.");
    const extension = String(fileName).split(".").pop().toLowerCase();
    if (extension === "csv") return parseCsv(text);
    if (extension === "xml") return parseAppleMusicXml(text);
    if (extension === "m3u" || extension === "m3u8") return parseM3u(text);
    throw new Error("Choose a Spotify CSV, Apple Music XML or M3U playlist file.");
  }

  window.TrackportPlaylist = Object.freeze({
    MAX_FILE_BYTES,
    MAX_TRACKS,
    parse,
    parseCsv,
    parseAppleMusicXml,
    parseM3u
  });
})();

"use strict";
(() => {
  const el = id => document.getElementById(id),
    jobs = [];
  let reference = null,
    pickerRef = null,
    lookupTask = null,
    youtubeTask = null,
    controller = null,
    active = false,
    zipping = false,
    closed = false;
  const msg = (id, t) => {
    const node = el(id);
    node.textContent = t || "";
    node.hidden = !t;
  };
  const duration = t => {
    const s = Math.max(0, Math.round(t));
    return Math.floor(s / 60) + ":" + String(s % 60).padStart(2, "0");
  };
  const checkSignal = s => {
    if (s.aborted) throw new DOMException("Stopped", "AbortError");
  };
  const trimExt = s => s.replace(/\.[a-z0-9]{1,6}$/i, "") || "Track";

  function basename(j) {
    if (j.file) return j.file.name;
    try {
      return decodeURIComponent(new URL(j.url).pathname.split("/").pop() || "Track");
    } catch {
      return "Track";
    }
  }

  function element(tag, cls, text) {
    const n = document.createElement(tag);
    if (cls) n.className = cls;
    if (text !== undefined) n.textContent = text;
    return n;
  }

  function button(text, cls, fn) {
    const b = element("button", cls, text);
    b.type = "button";
    b.addEventListener("click", fn);
    return b;
  }

  function tab(id, focus = false) {
    for (const t of document.querySelectorAll("[role=tab]")) {
      const selected = t.dataset.tab === id;
      t.setAttribute("aria-selected", String(selected));
      t.tabIndex = selected ? 0 : -1;
      el(t.dataset.tab + "-pane").hidden = !selected;
      if (selected && focus) t.focus();
    }
    msg("intake-msg", "");
  }
  const tabs = Array.from(document.querySelectorAll("[role=tab]"));
  tabs.forEach((b, i) => {
    b.onclick = () => tab(b.dataset.tab);
    b.onkeydown = e => {
      const j = {
        ArrowLeft: (i + tabs.length - 1) % tabs.length,
        ArrowRight: (i + 1) % tabs.length,
        Home: 0,
        End: tabs.length - 1
      } [e.key];
      if (j !== undefined) {
        e.preventDefault();
        tab(tabs[j].dataset.tab, true);
      }
    };
  });

  function setReference(r) {
    if (youtubeTask) {
      youtubeTask.abort();
      youtubeTask = null;
    }
    reference = r;
    el("reference").hidden = !r;
    el("attach-form").hidden = true;
    el("paired-url").value = "";
    el("youtube-sources").hidden = !r?.title;
    el("youtube-results").textContent = "";
    msg("youtube-msg", "");
    el("youtube-search").disabled = false;
    if (!r) return;
    el("ref-provider").textContent = r.provider;
    el("ref-title").textContent = r.title || "Song reference";
    el("ref-artist").textContent = r.artist || "";
    el("ref-open").href = r.url || "";
    el("ref-open").hidden = !r.url;
    el("apple-purchase-help").hidden = r.provider !== "Apple Music";
    el("ref-open").textContent = "Open in " + r.provider + " ↗";
    el("ref-note").textContent = r.unavailable ?
      "The catalog lookup was unavailable. You can still attach the full recording and use its own tags." :
      /playlist (file|link)$/.test(r.provider) ?
      "Playlist metadata only. Attach audio you have or review an alternate source." :
      "Attach the full recording you want to export.";
  }
  el("clear-ref").onclick = () => setReference(null);
  el("attach-url").onclick = () => {
    el("attach-form").hidden = false;
    el("paired-url").focus();
  };
  el("ref-form").onsubmit = async e => {
    e.preventDefault();
    if (lookupTask) lookupTask.abort();
    const task = new AbortController();
    lookupTask = task;
    setReference(null);
    msg("intake-msg", "");
    el("lookup").textContent = "Looking up…";
    el("lookup").disabled = true;
    try {
      const r = await Catalog.lookup(el("ref-url").value, task.signal);
      if (lookupTask === task) setReference(r);
    } catch (err) {
      if (!task.signal.aborted) msg("intake-msg", err.message);
    } finally {
      if (lookupTask === task) {
        lookupTask = null;
        el("lookup").textContent = "Look up track";
        el("lookup").disabled = false;
      }
    }
  };

  let importedPlaylist = null, importedPlaylistNote = "", autoTask = null;

  function renderPlaylist() {
    autoTask?.abort();
    autoTask = null;
    el("playlist-auto-status").hidden = true;
    const playlist = importedPlaylist?.playlists[Number(el("playlist-select").value) || 0],
      list = el("playlist-tracks");
    list.textContent = "";
    if (!playlist) {
      msg("playlist-msg", "No tracks were found in this playlist.");
      return;
    }
    const count = playlist.tracks.length;
    msg("playlist-msg", count + (count === 1 ? " track. " : " tracks. ") +
      (importedPlaylistNote ? importedPlaylistNote + " " : "") +
      "Tick tracks or Select all to download several, or use one track at a time.");
    playlistSelection = new Set();
    closeReview();
    updatePlaylistTools();
    playlist.tracks.forEach((track, index) => {
      const row = element("li", "alt-result"),
        details = element("label", "track-pick"),
        check = element("input"),
        text = element("div"),
        title = element("div", "alt-result-title", track.title),
        metaParts = [track.artist, track.album, track.duration ? duration(track.duration) : ""]
          .filter(Boolean),
        meta = element("span", "alt-result-meta", metaParts.join(" · ") || "Track details imported");
      check.type = "checkbox";
      check.dataset.index = String(index);
      check.setAttribute("aria-label", "Select track " + (index + 1) + ": " + track.title);
      check.onchange = () => {
        if (check.checked) playlistSelection.add(index);
        else playlistSelection.delete(index);
        updatePlaylistTools();
      };
      text.append(title, meta);
      details.append(check, text);
      const choose = button("Use track", "secondary", () => {
        setReference({
          provider: importedPlaylist.provider,
          title: track.title,
          artist: track.artist,
          album: track.album,
          duration: track.duration,
          url: ""
        });
        tab("ref");
        el("youtube-search").focus();
      });
      choose.setAttribute("aria-label", "Use track " + (index + 1) + ": " + track.title);
      row.append(details, choose);
      list.append(row);
    });
  }

  /* Whole-playlist and partial downloads. YouTube playlist tracks are the
     videos the user chose, so they go straight to the queue. Every other
     track gets a review list of YouTube matches; nothing is preselected and
     only the matches the user picks are queued. */
  const REVIEW_LIMIT = 500, VIDEO_ID = /^[A-Za-z0-9_-]{11}$/;
  let playlistSelection = new Set(), reviewTask = null, reviewPicks = new Map(),
    reviewSources = [];

  function currentPlaylist() {
    return importedPlaylist?.playlists[Number(el("playlist-select").value) || 0] || null;
  }
  function selectedIndexes() {
    const playlist = currentPlaylist();
    return playlist ? Array.from(playlistSelection).sort((a, b) => a - b)
      .filter(index => playlist.tracks[index]) : [];
  }
  function selectedTracks() {
    const playlist = currentPlaylist();
    return selectedIndexes().map(index => playlist.tracks[index]);
  }
  function unselect(indexes) {
    for (const index of indexes) playlistSelection.delete(index);
    for (const box of el("playlist-tracks").querySelectorAll("input[type=checkbox]")) {
      box.checked = playlistSelection.has(Number(box.dataset.index));
    }
  }
  const hasVideo = track => VIDEO_ID.test(track.videoId || "");
  function queueVideo(track) {
    return add({
      url: "https://www.youtube.com/watch?v=" + track.videoId,
      ref: trackRef(track),
      youtubeMatch: {
        id: track.videoId,
        title: track.title,
        channel: track.artist || "Unknown channel",
        duration: track.duration || null
      }
    });
  }
  function trackRef(track) {
    return {
      provider: importedPlaylist.provider,
      title: track.title,
      artist: track.artist,
      album: track.album,
      duration: track.duration,
      url: ""
    };
  }
  function updatePlaylistTools() {
    const playlist = currentPlaylist(), total = playlist ? playlist.tracks.length : 0,
      tracks = selectedTracks(), count = tracks.length, all = el("playlist-select-all"),
      batch = el("playlist-batch"), auto = el("playlist-auto"),
      busy = !!reviewTask || !!autoTask || active;
    all.checked = total > 0 && count === total;
    all.indeterminate = count > 0 && count < total;
    all.disabled = busy;
    batch.disabled = count === 0 || busy;
    auto.disabled = count === 0 || busy;
    const direct = tracks.filter(hasVideo).length, search = count - direct;
    batch.textContent = !count ? "Find matches" : !search ? "Add " + count + " to queue" :
      "Find matches for " + Math.min(search, REVIEW_LIMIT) + (direct ? " · add " + direct : "");
    for (const box of el("playlist-tracks").querySelectorAll("input[type=checkbox]")) {
      box.disabled = busy;
    }
  }
  el("playlist-select-all").onchange = () => {
    const playlist = currentPlaylist(), on = el("playlist-select-all").checked;
    playlistSelection = new Set(on && playlist ? playlist.tracks.map((_, index) => index) : []);
    for (const box of el("playlist-tracks").querySelectorAll("input[type=checkbox]")) box.checked = on;
    updatePlaylistTools();
  };
  function closeReview() {
    if (reviewTask) reviewTask.abort();
    reviewTask = null;
    reviewPicks = new Map();
    reviewSources = [];
    el("playlist-review").hidden = true;
    el("playlist-review-list").textContent = "";
    el("playlist-review-add").disabled = true;
  }
  function updateReviewAdd() {
    const count = reviewPicks.size;
    el("playlist-review-add").disabled = count === 0;
    el("playlist-review-add").textContent = count ?
      "Add " + count + " chosen to queue" : "Add chosen to queue";
  }
  function reviewGroup(track, index) {
    const item = element("li", "review-track"),
      head = element("div", "alt-result-title", track.title),
      meta = element("span", "alt-result-meta",
        [track.artist, track.album, track.duration ? duration(track.duration) : ""]
          .filter(Boolean).join(" · ")),
      status = element("span", "alt-result-meta", "Waiting to search…");
    item.append(head, meta, status);
    return { item, status, index };
  }
  function fillReviewGroup(group, track, matches) {
    group.status.textContent = matches.length ? "Pick one, or leave it skipped." : "No matches found.";
    if (!matches.length) return;
    const name = "review-pick-" + group.index,
      option = (labelText, value) => {
        const label = element("label", "review-option"),
          input = element("input");
        input.type = "radio";
        input.name = name;
        input.onchange = () => {
          if (value) reviewPicks.set(group.index, { track, match: value });
          else reviewPicks.delete(group.index);
          updateReviewAdd();
        };
        label.append(input, element("span", "", labelText));
        return { label, input };
      };
    const skip = option("Skip this track", null);
    skip.input.checked = true;
    group.item.append(skip.label);
    for (const match of matches) {
      const parts = [match.title, match.channel];
      if (match.duration) parts.push(duration(match.duration));
      if (track.duration && match.duration) {
        const difference = Math.abs(Math.round(track.duration - match.duration));
        if (difference > 5) parts.push("length differs by " + duration(difference));
      }
      group.item.append(option(parts.join(" · "), match).label);
    }
  }
  async function startReview(tracks) {
    /* tracks: [{ track, source }] where source is the playlist row index. */
    closeReview();
    const task = new AbortController(), list = el("playlist-review-list");
    reviewTask = task;
    reviewSources = tracks.map(item => item.source);
    el("playlist-review").hidden = false;
    updatePlaylistTools();
    el("playlist-review").scrollIntoView({ block: "start" });
    const groups = tracks.map(({ track }, index) => reviewGroup(track, index));
    groups.forEach((group, index) => {
      list.append(group.item);
    });
    let done = 0, failed = 0, next = 0, usedDirect = false, usedSecond = false;
    const status = () => msg("playlist-review-msg", "Searched " + done + " of " + tracks.length +
      (failed ? " · " + failed + " failed" : "") +
      (usedSecond ? " · second proxy used" : "") +
      (usedDirect ? " · backup route used (direct connection)" : "") +
      (done < tracks.length ? " · searching through Trackport’s server…" :
        ". Nothing is selected automatically; pick the matches you want."));
    status();
    async function worker() {
      while (!task.signal.aborted && next < tracks.length) {
        const index = next++, track = tracks[index].track, group = groups[index];
        group.status.textContent = "Searching…";
        try {
          const found = await YouTube.search(track, task.signal);
          if (found.direct) usedDirect = true;
          if (found.route === "second") usedSecond = true;
          fillReviewGroup(group, track, found);
        } catch (err) {
          if (task.signal.aborted) return;
          failed++;
          group.status.textContent = "Search failed: " + (err.message || "try again later.");
        }
        done++;
        if (reviewTask === task) status();
      }
    }
    await Promise.all([worker(), worker()]);
    if (reviewTask === task) {
      reviewTask = null;
      updatePlaylistTools();
    }
  }
  el("playlist-batch").onclick = () => {
    const playlist = currentPlaylist(), indexes = selectedIndexes();
    if (!playlist || !indexes.length || reviewTask || autoTask) return;
    const direct = indexes.filter(index => hasVideo(playlist.tracks[index])),
      search = indexes.filter(index => !hasVideo(playlist.tracks[index]));
    for (const index of direct) queueVideo(playlist.tracks[index]);
    if (direct.length) {
      unselect(direct);
      refresh();
    }
    const batch = search.slice(0, REVIEW_LIMIT), left = search.length - batch.length;
    let note = direct.length ? "Added " + direct.length + (direct.length === 1 ? " track" : " tracks") +
      " to the queue. " : "";
    if (batch.length) {
      note += "Pick matches below" + (left ? "; the other " + left +
        " stay selected for the next round." : ".");
      startReview(batch.map(index => ({ track: playlist.tracks[index], source: index })));
    } else {
      note += "Tap Render queue to download.";
    }
    msg("playlist-msg", note);
    updatePlaylistTools();
  };
  function autoStatus(text, searching) {
    el("playlist-auto-status").hidden = false;
    el("playlist-auto-msg").textContent = text;
    el("playlist-auto-cancel").textContent = searching ? "Cancel search" : "Dismiss";
  }
  async function autoDownloadSelected() {
    const playlist = currentPlaylist(), allIndexes = selectedIndexes();
    if (!playlist || !allIndexes.length || reviewTask || autoTask || active || closed) return;
    const indexes = allIndexes.slice(0, REVIEW_LIMIT),
      remaining = allIndexes.length - indexes.length,
      direct = indexes.filter(index => hasVideo(playlist.tracks[index])),
      searches = indexes.filter(index => !hasVideo(playlist.tracks[index])),
      task = new AbortController();
    autoTask = task;
    updatePlaylistTools();
    let done = 0, failed = 0, missing = 0, next = 0, usedDirect = false, usedSecond = false;
    const matches = [];
    const progress = () => autoStatus(
      "Searching " + done + " of " + searches.length + " tracks; " +
      (matches.length + direct.length) + " ready so far." +
      (remaining ? " " + remaining + " beyond this round remain selected." : ""),
      true
    );
    progress();
    async function worker() {
      while (!task.signal.aborted && next < searches.length) {
        const index = searches[next++], track = playlist.tracks[index];
        try {
          const results = await YouTube.search(track, task.signal);
          if (results.direct) usedDirect = true;
          if (results.route === "second") usedSecond = true;
          if (results.length) matches.push({ index, track, match: results[0] });
          else missing++;
        } catch (error) {
          if (task.signal.aborted) return;
          failed++;
        }
        done++;
        if (autoTask === task) progress();
      }
    }
    await Promise.all([worker(), worker()]);
    if (autoTask !== task) return;
    autoTask = null;
    if (task.signal.aborted) {
      autoStatus("Search cancelled. Nothing was added; your selection is unchanged.", false);
      updatePlaylistTools();
      return;
    }
    const queued = [], completedIndexes = [],
      resolved = [
        ...direct.map(index => ({ index, track: playlist.tracks[index] })),
        ...matches
      ].sort((a, b) => a.index - b.index);
    for (const { index, track, match } of resolved) {
      queued.push(match ? add({
        url: "https://www.youtube.com/watch?v=" + match.id,
        ref: trackRef(track),
        youtubeMatch: match
      }) : queueVideo(track));
      completedIndexes.push(index);
    }
    unselect(completedIndexes);
    refresh();
    updatePlaylistTools();
    const outcome = [];
    if (matches.length) outcome.push("Used the first YouTube result for " + matches.length +
      (matches.length === 1 ? " track." : " tracks."));
    if (direct.length) outcome.push("Added " + direct.length + " YouTube playlist " +
      (direct.length === 1 ? "video" : "videos") + " directly.");
    if (!outcome.length) outcome.push("No tracks were added.");
    if (missing) outcome.push(missing + (missing === 1 ? " track had" : " tracks had") +
      " no results.");
    if (failed) outcome.push(failed + (failed === 1 ? " search failed." : " searches failed."));
    if (usedDirect) outcome.push("Some searches used the backup route (direct connection).");
    if (usedSecond) outcome.push("Some searches used the second proxy.");
    if (missing || failed) outcome.push("Those tracks remain selected.");
    if (remaining) outcome.push(remaining + " more remain selected for the next round.");
    autoStatus(
      outcome.join(" "),
      false
    );
    if (queued.length) {
      el("queue-title").scrollIntoView({ block: "start" });
      await runQueue(queued);
    }
  }
  el("playlist-auto").onclick = autoDownloadSelected;
  el("playlist-auto-cancel").onclick = () => {
    if (autoTask) {
      autoTask.abort();
      return;
    }
    el("playlist-auto-status").hidden = true;
  };
  el("playlist-review-cancel").onclick = () => {
    closeReview();
    updatePlaylistTools();
  };
  el("playlist-review-add").onclick = () => {
    const picks = Array.from(reviewPicks.values());
    if (!picks.length) return;
    for (const { track, match } of picks) add({
      url: "https://www.youtube.com/watch?v=" + match.id,
      ref: trackRef(track),
      youtubeMatch: match
    });
    refresh();
    unselect(reviewSources);
    closeReview();
    updatePlaylistTools();
    msg("playlist-msg", "Added " + picks.length + (picks.length === 1 ? " track" : " tracks") +
      " to the queue. Tap Render queue to download.");
  };

  function showImportedPlaylist(parsed, heading, note = "") {
    importedPlaylist = parsed;
    importedPlaylistNote = note;
    el("playlist-name").textContent = heading;
    const selector = el("playlist-select");
    selector.textContent = "";
    parsed.playlists.forEach((playlist, index) => {
      const option = element("option", "", playlist.name || "Playlist " + (index + 1));
      option.value = String(index);
      selector.append(option);
    });
    el("playlist-select-label").hidden = parsed.playlists.length < 2;
    el("playlist-preview").hidden = false;
    renderPlaylist();
  }

  /* Playlist links are read by the on-device server through the configured
     proxy or Tor. Only the Android server has this action. */
  const playlistLinkForm = el("playlist-link-form");
  let playlistLinkTask = null;
  if (window.TrackportAndroid) playlistLinkForm.hidden = false;
  playlistLinkForm.onsubmit = async e => {
    e.preventDefault();
    const value = el("playlist-link").value.trim();
    msg("playlist-error", "");
    if (!value) {
      msg("playlist-error", "Paste a public Spotify, Apple Music or YouTube playlist link.");
      return;
    }
    if (playlistLinkTask) playlistLinkTask.abort();
    const task = new AbortController(), submit = el("playlist-link-load");
    playlistLinkTask = task;
    submit.disabled = true;
    submit.textContent = "Loading…";
    try {
      const r = await Transfer.webFetch("/api/playlist-link", value, task.signal);
      const route = r.headers.get("X-Trackport-Route");
      const directRoute = route === "direct", secondRoute = route === "second";
      const parsed = await r.json();
      if (!parsed || !Array.isArray(parsed.playlists) || !parsed.playlists.length) {
        throw Error("No tracks were found. Check that the playlist is public.");
      }
      if (playlistLinkTask === task) {
        const note = [parsed.note || "",
          directRoute ? "Loaded through the backup route (direct connection)." : "",
          secondRoute ? "Loaded through the second proxy." : ""]
          .filter(Boolean).join(" ");
        showImportedPlaylist(parsed, parsed.playlists[0].name || parsed.provider, note);
      }
    } catch (err) {
      if (!task.signal.aborted) {
        importedPlaylist = null;
        el("playlist-preview").hidden = true;
        msg("playlist-error", err.message || "Could not read this playlist link.");
      }
    } finally {
      if (playlistLinkTask === task) {
        playlistLinkTask = null;
        submit.disabled = false;
        submit.textContent = "Load playlist";
      }
    }
  };

  el("playlist-choose").onclick = () => {
    el("playlist-picker").value = "";
    el("playlist-picker").click();
  };
  el("playlist-picker").onchange = async () => {
    const file = el("playlist-picker").files?.[0];
    if (!file) return;
    msg("playlist-error", "");
    if (file.size > TrackportPlaylist.MAX_FILE_BYTES) {
      msg("playlist-error", "Playlist files must be 5 MiB or smaller.");
      return;
    }
    try {
      showImportedPlaylist(TrackportPlaylist.parse(file.name, await file.text()), file.name);
    } catch (err) {
      importedPlaylist = null;
      el("playlist-preview").hidden = true;
      msg("playlist-error", err.message || "Could not read this playlist file.");
    }
  };
  el("playlist-select").onchange = renderPlaylist;
  el("clear-playlist").onclick = () => {
    closeReview();
    autoTask?.abort();
    autoTask = null;
    el("playlist-auto-status").hidden = true;
    importedPlaylist = null;
    importedPlaylistNote = "";
    el("playlist-picker").value = "";
    el("playlist-preview").hidden = true;
    el("playlist-tracks").textContent = "";
    msg("playlist-error", "");
  };

  function renderYouTubeResults(matches, track) {
    const list = el("youtube-results");
    list.textContent = "";
    if (!matches.length) {
      msg("youtube-msg", "No matches found. Try another catalog link or search again.");
      return;
    }
    msg("youtube-msg", (matches.direct ? "Backup route used: direct connection. " :
        matches.route === "second" ? "Second proxy used. " : "") +
      "Choose a match to add it to the queue. Nothing is selected automatically.");
    for (const match of matches) {
      const row = element("li", "alt-result"),
        details = element("div"),
        title = element("div", "alt-result-title", match.title),
        metaParts = [match.channel];
      if (match.duration) metaParts.push(duration(match.duration));
      if (track.duration && match.duration) {
        const difference = Math.abs(Math.round(track.duration - match.duration));
        if (difference > 5) metaParts.push("length differs by " + duration(difference));
      }
      const meta = element("span", "alt-result-meta", metaParts.join(" · "));
      details.append(title, meta);
      const choose = button("Add to queue", "secondary", () => {
        if (!reference || reference !== track) return;
        add({
          url: "https://www.youtube.com/watch?v=" + match.id,
          ref: track,
          youtubeMatch: match
        });
        refresh();
        msg("youtube-msg", "Added “" + match.title + "” to the queue.");
      });
      row.append(details, choose);
      list.append(row);
    }
  }
  el("youtube-search").onclick = async () => {
    if (!reference?.title) return;
    if (youtubeTask) youtubeTask.abort();
    const task = new AbortController();
    youtubeTask = task;
    el("youtube-search").disabled = true;
    el("youtube-results").textContent = "";
    msg("youtube-msg", "Searching YouTube through Trackport’s server…");
    try {
      const matches = await YouTube.search(reference, task.signal);
      if (youtubeTask === task && reference) renderYouTubeResults(matches, reference);
    } catch (err) {
      if (youtubeTask === task && !task.signal.aborted) msg("youtube-msg", err.message);
    } finally {
      if (youtubeTask === task) {
        youtubeTask = null;
        el("youtube-search").disabled = false;
      }
    }
  };

  function add(j) {
    j.state = "queued";
    j.note = "Queued";
    j.label = j.ref?.title || trimExt(basename(j));
    jobs.push(j);
    msg("queue-msg", "");
    return j;
  }

  function addFiles(files, ref) {
    for (const file of files) add({
      file,
      ref
    });
    refresh();
  }

  function pick(r) {
    pickerRef = r;
    el("picker").multiple = !r;
    el("picker").value = "";
    el("picker").click();
  }
  el("choose").onclick = () => pick(null);
  el("attach-file").onclick = () => pick(reference);
  el("picker").onchange = () => {
    const files = Array.from(el("picker").files);
    if (files.length) {
      addFiles(files, pickerRef);
      if (pickerRef) setReference(null);
    }
    pickerRef = null;
  };
  const drop = el("drop");
  for (const event of ["dragover", "dragenter"]) {
    drop.addEventListener(event, e => {
      e.preventDefault();
      drop.classList.add("drag");
    });
  }
  for (const event of ["dragleave", "drop"]) {
    drop.addEventListener(event, e => {
      e.preventDefault();
      drop.classList.remove("drag");
    });
  }
  drop.addEventListener("drop", e => addFiles(Array.from(e.dataTransfer.files), null));
  document.addEventListener("dragover", e => e.preventDefault());
  document.addEventListener("drop", e => e.preventDefault());

  function urlForm(e, input, r) {
    e.preventDefault();
    try {
      const url = Catalog.direct(el(input).value);
      add({
        url,
        ref: r
      });
      el(input).value = "";
      if (r) setReference(null);
      msg("intake-msg", "");
      refresh();
    } catch (err) {
      msg("intake-msg", err.message);
    }
  }
  el("url-form").onsubmit = e => urlForm(e, "direct-url", null);
  el("attach-form").onsubmit = e => urlForm(e, "paired-url", reference);
  const desc = j => j.youtubeMatch ? "YouTube source" :
    j.ref ? j.ref.provider + " reference" : j.file ? "Local file" : "Direct download";

  function remove(j) {
    if (j.objectURL) URL.revokeObjectURL(j.objectURL);
    const i = jobs.indexOf(j);
    if (i >= 0) jobs.splice(i, 1);
    msg("queue-msg", "");
    refresh();
  }

  function updateRow(j) {
    if (!j.nodes) return;
    const n = j.nodes;
    n.title.textContent = j.label;
    n.sub.textContent = desc(j) + " · " + j.note;
    n.sub.className = "row-sub" + (j.state === "error" ? " row-error" : "");
    n.progress.hidden = j.percent === undefined;
    if (j.percent !== undefined) n.progress.value = j.percent;
  }

  function refresh() {
    el("count").textContent = String(jobs.length);
    el("empty").hidden = !!jobs.length;
    const retry = jobs.some(j => j.state === "error"),
      todo = jobs.some(j => j.state === "queued" || j.state === "error");
    el("run").disabled = active || zipping || !todo || closed;
    el("run").hidden = active;
    el("run").textContent = retry && !jobs.some(j => j.state === "queued") ? "Retry failed" :
      "Render queue";
    el("stop").hidden = !active;
    el("quality").disabled = active || closed;
    el("bundle").disabled = active || zipping || closed || !jobs.some(j => j.state === "ready");
    el("quit").disabled = active || zipping || closed;
    const list = el("jobs");
    list.textContent = "";
    jobs.forEach((j, i) => {
      const row = element("li", "job"),
        num = element("span", "num", String(i + 1).padStart(2, "0"));
      const details = element("div"),
        title = element("div", "job-title"),
        sub = element("div", "row-sub"),
        progress = element("progress");
      progress.max = 100;
      progress.setAttribute("aria-label", "Encoding progress");
      details.append(title, sub);
      if (j.ref) {
        const source = element("a", "source-link", "Open in " + j.ref.provider + " ↗");
        source.href = j.ref.url;
        source.target = "_blank";
        source.rel = "noreferrer";
        details.append(source);
      }
      details.append(progress);
      const actions = element("div", "job-actions");
      if (j.state === "ready") {
        const listen = button(j.listening ? "Hide player" : "Listen", "text-btn", () => {
          j.listening = !j.listening;
          refresh();
        });
        const save = button("Save MP3", "secondary", () => Transfer.save(j.objectURL, j.outName));
        actions.append(listen, save);
      }
      const del = button("Remove", "text-btn", () => remove(j));
      del.disabled = active || zipping;
      del.setAttribute("aria-label", "Remove " + j.label);
      actions.append(del);
      row.append(num, details, actions);
      if (j.state === "ready" && j.listening) {
        const wrap = element("div", "play-row"),
          player = document.createElement("audio");
        player.controls = true;
        player.src = j.objectURL;
        player.setAttribute("aria-label", j.label);
        wrap.append(player);
        row.append(wrap);
      }
      list.append(row);
      j.nodes = {
        title,
        sub,
        progress
      };
      updateRow(j);
    });
  }

  function step(j, n, p) {
    j.note = n;
    j.percent = p;
    updateRow(j);
    updateNativeWork(n);
  }
  function setNativeWork(active, status) {
    const bridge = window.TrackportAndroid;
    if (!bridge || typeof bridge.setWorkActive !== "function") return true;
    try {
      return bridge.setWorkActive(active, status || "") !== false;
    } catch {
      return false;
    }
  }
  function updateNativeWork(status) {
    const bridge = window.TrackportAndroid;
    if (!bridge || typeof bridge.updateWorkStatus !== "function") return;
    try {
      bridge.updateWorkStatus(status || "");
    } catch {}
  }
  async function render(j, bitrate, signal) {
    j.sourceRoute = "";
    j.retried = false;
    step(j, j.file ? "Reading file…" : "Downloading full audio…");
    /* A failed download gets one automatic retry. A user stop, a bad link
       or a local file error is not retried. */
    let buffer = await Transfer.loadSource(j, signal, () => {
      j.retried = true;
      step(j, "First try failed. Retrying once…");
    });
    checkSignal(signal);
    const info = AudioFiles.inspect(new Uint8Array(buffer), basename(j)),
      tags = {
        ...(info.tags || {})
      };
    for (const key of ["title", "artist", "album"]) {
      if (j.ref?.[key]) tags[key] = j.ref[key];
    }
    if (!tags.title) tags.title = trimExt(basename(j));
    j.label = tags.title;
    let seconds, blob, note;
    if (info.isMp3) {
      seconds = info.duration;
      blob = j.file || new Blob([buffer], {
        type: "audio/mpeg"
      });
      if (blob.type !== "audio/mpeg") blob = blob.slice(0, blob.size, "audio/mpeg");
      note = "Original MP3 copied";
    } else {
      step(j, "Decoding audio…");
      const audio = await AudioFiles.decode(buffer, signal);
      buffer = null;
      checkSignal(signal);
      seconds = audio.duration;
      step(j, "Encoding MP3…", 0);
      const chunks = await Transfer.encode(audio, bitrate, signal, n => step(j, "Encoding MP3 · " +
        n + "%", n));
      blob = new Blob([AudioFiles.tagBytes(tags), ...chunks], {
        type: "audio/mpeg"
      });
      note = "MP3 · " + bitrate + " kbps";
    }
    checkSignal(signal);
    const used = new Set(jobs.filter(other => other !== j && other.outName).map(other => other
      .outName.toLocaleLowerCase("en-US")));
    j.outName = Transfer.unique((tags.artist ? tags.artist + " - " : "") + tags.title, used);
    j.blob = blob;
    j.objectURL = URL.createObjectURL(blob);
    j.label = j.outName;
    j.state = "ready";
    if (j.sourceRoute === "direct") note += " · Backup route: direct connection";
    else if (j.sourceRoute === "second") note += " · Second proxy used";
    if (j.retried) note += " · Retried once";
    j.note = note + " · " + duration(seconds);
    if (j.ref?.duration && Math.abs(seconds - j.ref.duration) > Math.max(5, j.ref.duration * .05)) j
      .note += " · Duration differs from the catalog (" + duration(j.ref.duration) +
      "). Check the attached version.";
    j.percent = undefined;
  }
  async function runQueue(onlyJobs = null) {
    if (active || closed) return;
    const bitrate = Number(el("quality").value),
      batch = (onlyJobs || jobs).filter(j => j.state === "queued" || j.state === "error");
    if (!batch.length) return;
    if (!setNativeWork(true, "Preparing exports…")) {
      msg("queue-msg",
        "Android could not start background protection. Keep Trackport open while exports run.");
      return;
    }
    active = true;
    updatePlaylistTools();
    controller = new AbortController();
    const signal = controller.signal;
    msg("queue-msg", "");
    el("stop").disabled = false;
    refresh();
    try {
      for (const j of batch) {
        if (signal.aborted) break;
        j.state = "working";
        try {
          await render(j, bitrate, signal);
        } catch (err) {
          j.percent = undefined;
          j.state = signal.aborted ? "queued" : "error";
          j.note = signal.aborted ? "Stopped · Ready to retry" : (err.message ||
            "The export failed.");
        }
        refresh();
      }
    } finally {
      const stopped = signal.aborted;
      active = false;
      controller = null;
      setNativeWork(false, "");
      refresh();
      updatePlaylistTools();
      const ready = batch.filter(j => j.state === "ready").length,
        total = onlyJobs ? batch.length : jobs.length;
      msg("queue-msg", (stopped ? "Stopped. " : "") + ready + " of " + total +
        " ready to save.");
    }
  }
  el("run").onclick = () => runQueue();
  el("stop").onclick = () => {
    controller?.abort();
    el("stop").disabled = true;
    msg("queue-msg", "Stopping the current track…");
  };
  el("bundle").onclick = async () => {
    if (active || zipping) return;
    const ready = jobs.filter(j => j.state === "ready");
    if (!ready.length) return;
    if (!setNativeWork(true, "Preparing ZIP for transfer…")) {
      msg("queue-msg",
        "Android could not start background protection. Keep Trackport open while the ZIP is prepared.");
      return;
    }
    zipping = true;
    refresh();
    msg("queue-msg", "Preparing " + ready.length + " MP3" + (ready.length === 1 ? "" : "s") +
      " for transfer…");
    try {
      const b = await Transfer.zip(ready),
        url = URL.createObjectURL(b);
      Transfer.save(url, "Trackport-MP3s.zip");
      setTimeout(() => URL.revokeObjectURL(url), 90000);
      msg("queue-msg", ready.length + " MP3" + (ready.length === 1 ? "" : "s") +
        " included in the ZIP.");
    } catch (e) {
      msg("queue-msg", e.message);
    } finally {
      zipping = false;
      setNativeWork(false, "");
      refresh();
    }
  };
  el("help").onclick = () => el("guide").showModal();
  el("close-help").onclick = () => el("guide").close();
  el("quit").onclick = async () => {
    if (jobs.length && !confirm("End this session and discard the queue? Save your MP3s first."))
      return;
    try {
      await Transfer.webFetch("/api/quit", "");
      closed = true;
      lookupTask?.abort();
      document.querySelectorAll("main button,main input,main select").forEach(n => n.disabled =
        true);
      msg("queue-msg", "Session ended. You can close this tab.");
    } catch (e) {
      msg("queue-msg", e.message);
    }
  };
  window.addEventListener("beforeunload", e => {
    if (active || zipping) {
      e.preventDefault();
      e.returnValue = "";
    }
  });

  /* Proxy settings: saved on every change, applied to all downloads. */
  const proxyEls = {
    enabled: el("proxy-enabled"),
    url: el("proxy-url"),
    user: el("proxy-user"),
    pass: el("proxy-pass"),
    secondEnabled: el("proxy-second-enabled"),
    secondUrl: el("proxy-second-url"),
    secondUser: el("proxy-second-user"),
    secondPass: el("proxy-second-pass"),
    backup: el("proxy-backup"),
    test: el("proxy-test")
  };
  const filterEls = {
    catalog: el("filter-catalog"),
    youtube: el("filter-youtube"),
    audio: el("filter-audio"),
    domains: el("blocked-domains")
  };
  /* On-device request filters are enforced only by the Android service. */
  if (window.TrackportAndroid) el("local-filter").hidden = false;
  function showProxy() {
    const p = Proxy.current;
    proxyEls.enabled.checked = p.enabled;
    proxyEls.url.value = p.url;
    proxyEls.user.value = p.username;
    proxyEls.pass.value = p.password;
    proxyEls.secondEnabled.checked = !!p.secondEnabled;
    proxyEls.secondUrl.value = p.secondUrl || "";
    proxyEls.secondUser.value = p.secondUsername || "";
    proxyEls.secondPass.value = p.secondPassword || "";
    proxyEls.backup.checked = !!p.backup;
    for (const category of Proxy.filterCategories) {
      filterEls[category].checked = p.categories.includes(category);
    }
    filterEls.domains.value = p.blockedDomains;
  }
  function saveProxy() {
    const p = {
      enabled: proxyEls.enabled.checked,
      url: proxyEls.url.value.trim(),
      username: proxyEls.user.value,
      password: proxyEls.pass.value,
      secondEnabled: proxyEls.secondEnabled.checked,
      secondUrl: proxyEls.secondUrl.value.trim(),
      secondUsername: proxyEls.secondUser.value,
      secondPassword: proxyEls.secondPass.value,
      backup: proxyEls.backup.checked
    };
    /* Never save a broken proxy setting: an enabled proxy needs a valid URL
       and header-safe credentials, or every request would fail closed. The
       last valid saved setting stays active while the fields show the edit. */
    if (p.enabled && !Proxy.validUrl(p.url)) {
      msg("proxy-msg", "Enter a valid proxy URL (http://, https:// or socks5://).");
      return null;
    }
    if (p.secondEnabled && !Proxy.validUrl(p.secondUrl)) {
      msg("proxy-msg", "Enter a valid second proxy URL (http://, https:// or socks5://).");
      return null;
    }
    if (!Proxy.validCredentials(p.username, p.password) ||
        !Proxy.validCredentials(p.secondUsername, p.secondPassword)) {
      msg("proxy-msg",
        "Check proxy credentials for spaces, quotes, backslashes, or a colon in the username.");
      return null;
    }
    Proxy.save(p);
    msg("proxy-msg", "");
    return p;
  }
  function saveFilters() {
    const blockedDomains = filterEls.domains.value,
      parsed = Proxy.parseBlockedDomains(blockedDomains);
    /* Do not save a rule list that would block every request. The previous
       valid rules stay active until the entry is fixed. */
    if (!parsed.valid) {
      msg("filter-msg", parsed.error);
      return false;
    }
    const categories = Proxy.filterCategories.filter(category => filterEls[category].checked);
    Proxy.save({ categories, blockedDomains });
    msg("filter-msg", "Saved on this device. Filters apply to Trackport requests.");
    return true;
  }
  proxyEls.form = el("proxy-form");
  proxyEls.form.addEventListener("submit", e => {
    e.preventDefault();
    saveProxy();
  });
  for (const key of ["enabled", "url", "user", "pass", "secondEnabled", "secondUrl", "secondUser", "secondPass", "backup"]) {
    proxyEls[key].addEventListener("change", saveProxy);
  }
  for (const category of Proxy.filterCategories) {
    filterEls[category].addEventListener("change", saveFilters);
  }
  filterEls.domains.addEventListener("change", saveFilters);
  proxyEls.test.onclick = async () => {
    if (!saveProxy()) return;
    proxyEls.test.disabled = true;
    msg("proxy-msg", "Testing proxy…");
    try {
      const r = await Proxy.test();
      msg("proxy-msg", "Proxy works · " + r.ms + " ms" + (r.detail ? " · " + r.detail : ""));
    } catch (e) {
      msg("proxy-msg", "Proxy test failed: " + (e.message ||
        "Could not reach the test address through the proxy."));
    } finally {
      proxyEls.test.disabled = false;
    }
  };
  const torUse = el("tor-use"), torCheck = el("tor-check");
  if (Proxy.torAvailable) {
    torUse.hidden = false;
    torCheck.hidden = false;
    el("tor-hint").hidden = false;
  }
  const orbotOpen = el("orbot-open"), bridge = window.TrackportAndroid;
  function showOrbotButton() {
    if (!bridge || typeof bridge.orbotInstalled !== "function") return;
    orbotOpen.hidden = false;
    orbotOpen.textContent = bridge.orbotInstalled() ? "Open Orbot" : "Install Orbot";
  }
  orbotOpen.onclick = () => {
    const result = bridge.openOrbot();
    if (result === "store") {
      msg("proxy-msg", "Install Orbot from the store, start it, then come back and tap Use Tor.");
    } else if (result === "opened") {
      msg("proxy-msg", "Start Tor in Orbot, then come back and tap Check Tor.");
    } else {
      msg("proxy-msg", "No app store was found. Install Orbot from orbot.app or F-Droid.");
    }
  };
  document.addEventListener("visibilitychange", () => {
    if (!document.hidden) showOrbotButton();
  });
  showOrbotButton();
  torUse.onclick = () => {
    Proxy.useTor();
    showProxy();
    msg("proxy-msg", "Tor proxy saved. Start Orbot, then tap Check Tor.");
  };
  torCheck.onclick = async () => {
    if (!saveProxy()) return;
    torCheck.disabled = true;
    msg("proxy-msg", "Checking Tor…");
    try {
      msg("proxy-msg", await Proxy.checkTor());
    } catch (e) {
      msg("proxy-msg", "Tor check failed: " + (e.message ||
        "Could not reach Orbot. Start Orbot and try again."));
    } finally {
      torCheck.disabled = false;
    }
  };
  showProxy();
  /* YouTube cookies file: off by default. The page keeps only the file name;
     the local server holds the cookies for this session and deletes them on
     clear or session end. */
  const cookieEls = {
    choose: el("cookies-choose"),
    clear: el("cookies-clear"),
    picker: el("cookies-picker"),
    status: el("cookies-status"),
    msg: el("cookies-msg")
  };
  function showCookies() {
    const c = Proxy.cookies;
    cookieEls.clear.hidden = !c.on;
    cookieEls.status.textContent = c.on ?
      "On: " + c.name + " · used for YouTube requests in this session." :
      "Off. Trackport does not use cookies.";
  }
  cookieEls.choose.onclick = () => {
    cookieEls.picker.value = "";
    cookieEls.picker.click();
  };
  cookieEls.picker.onchange = async () => {
    const file = cookieEls.picker.files?.[0];
    if (!file) return;
    msg("cookies-msg", "");
    try {
      if (file.size > 256 * 1024) throw Error("The cookies file is too large. Use a file up to 256 KiB.");
      await Proxy.setCookies(file.name, await file.text());
      msg("cookies-msg", "Cookies file loaded for this session.");
    } catch (err) {
      msg("cookies-msg", err.message || "Could not load the cookies file.");
    } finally {
      cookieEls.picker.value = "";
      showCookies();
    }
  };
  cookieEls.clear.onclick = async () => {
    cookieEls.clear.disabled = true;
    msg("cookies-msg", "");
    try {
      await Proxy.clearCookies();
      msg("cookies-msg", "Cookies removed.");
    } catch (err) {
      msg("cookies-msg", err.message || "Could not remove the cookies.");
    } finally {
      cookieEls.clear.disabled = false;
      showCookies();
    }
  };
  showCookies();
  refresh();
})();

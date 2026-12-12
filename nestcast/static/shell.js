(function () {
  "use strict";

  const state = {
    config: null,
    activePath: "/",
    activeUrl: "",
    drawerOpen: false,
    sleeping: false,
    sleepEnteredAt: 0,
    sleepHintTimer: null,
    frameLoaded: false,
    playback: null,
    devices: [],
    playlists: [],
    selectedDeviceId: null,
    selectedCastName: null,
    wakingName: null,
    spotifyPollTimer: null,
    seeking: false,
    adjustingVolume: false,
  };

  const el = {
    frame: document.getElementById("site-frame"),
    bookmarkBar: document.getElementById("bookmark-bar"),
    btnBack: document.getElementById("btn-back"),
    btnReload: document.getElementById("btn-reload"),
    btnSleep: document.getElementById("btn-sleep"),
    sleepOverlay: document.getElementById("sleep-overlay"),
    sleepHint: document.getElementById("sleep-hint"),
    btnDockCollapse: document.getElementById("btn-dock-collapse"),
    dockRestoreBtn: document.getElementById("dock-restore-btn"),
    dock: document.getElementById("floating-dock"),
    backdrop: document.getElementById("drawer-backdrop"),
    drawer: document.getElementById("spotify-drawer"),
    btnExpandSpotify: document.getElementById("btn-expand-spotify"),
    btnMinimizeSpotify: document.getElementById("btn-minimize-spotify"),
    btnMiniPlay: document.getElementById("btn-mini-play"),
    miniPlayIcon: document.getElementById("mini-play-icon"),
    miniTrack: document.getElementById("mini-track"),
    miniArtist: document.getElementById("mini-artist"),
    unlinkedBanner: document.getElementById("spotify-unlinked"),
    errorBanner: document.getElementById("spotify-error"),
    errorText: document.getElementById("spotify-error-text"),
    btnDismissError: document.getElementById("btn-dismiss-error"),
    controlsBody: document.getElementById("spotify-controls"),
    drawerArt: document.getElementById("drawer-art"),
    drawerTrack: document.getElementById("drawer-track"),
    drawerArtist: document.getElementById("drawer-artist"),
    timeElapsed: document.getElementById("time-elapsed"),
    timeTotal: document.getElementById("time-total"),
    seekSlider: document.getElementById("seek-slider"),
    btnPrev: document.getElementById("btn-prev"),
    btnPlayPause: document.getElementById("btn-play-pause"),
    btnNext: document.getElementById("btn-next"),
    volumeSlider: document.getElementById("volume-slider"),
    volumeValue: document.getElementById("volume-value"),
    deviceChips: document.getElementById("device-chips"),
    playlistChips: document.getElementById("playlist-chips"),
  };

  function formatMs(ms) {
    const totalSec = Math.max(0, Math.floor((ms || 0) / 1000));
    const mins = Math.floor(totalSec / 60);
    const secs = totalSec % 60;
    return `${mins}:${secs < 10 ? "0" : ""}${secs}`;
  }

  function joinTargetUrl(baseUrl, path) {
    const cleanBase = baseUrl.replace(/\/+$/, "");
    const cleanPath = path.startsWith("/") ? path : `/${path}`;
    return `${cleanBase}${cleanPath}`;
  }

  function resolveBookmarkUrl(bm) {
    if (bm && bm.url) {
      return bm.url;
    }
    return joinTargetUrl(state.config.target_url, (bm && bm.path) || "/");
  }

  function navigateFrame(path, directUrl) {
    if (!state.config) return;
    const url = directUrl || joinTargetUrl(state.config.target_url, path || "/");
    state.activePath = path || "/";
    state.activeUrl = url;
    state.frameLoaded = true;
    el.frame.src = url;
    renderBookmarks();
  }

  function enterSleep(notifyServer) {
    setDrawerOpen(false);
    state.sleeping = true;
    state.sleepEnteredAt = Date.now();
    el.sleepOverlay.classList.remove("hidden");
    el.sleepHint.classList.remove("faded");
    if (state.sleepHintTimer) {
      window.clearTimeout(state.sleepHintTimer);
    }
    state.sleepHintTimer = window.setTimeout(() => {
      el.sleepHint.classList.add("faded");
    }, 2500);
    if (notifyServer) {
      fetch("/api/sleep", { method: "POST" }).catch(() => {});
    }
  }

  function exitSleep(notifyServer) {
    if (!state.sleeping) return;
    if (Date.now() - state.sleepEnteredAt < 400) return;
    state.sleeping = false;
    if (state.sleepHintTimer) {
      window.clearTimeout(state.sleepHintTimer);
      state.sleepHintTimer = null;
    }
    el.sleepOverlay.classList.add("hidden");
    if (!state.frameLoaded && state.config) {
      navigateFrame(state.config.default_path || "/");
    }
    if (notifyServer) {
      fetch("/api/wake", { method: "POST" }).catch(() => {});
    }
  }

  function renderBookmarks() {
    if (!state.config) return;
    el.bookmarkBar.innerHTML = "";
    (state.config.bookmarks || []).forEach((bm) => {
      const bmUrl = resolveBookmarkUrl(bm);
      const btn = document.createElement("button");
      btn.type = "button";
      btn.className = `nav-btn${state.activeUrl === bmUrl ? " active" : ""}`;
      btn.textContent = bm.label;
      btn.addEventListener("click", () => navigateFrame(bm.path, bm.url));
      el.bookmarkBar.appendChild(btn);
    });
  }

  function setDrawerOpen(open) {
    state.drawerOpen = open;
    el.drawer.classList.toggle("hidden", !open);
    el.backdrop.classList.toggle("hidden", !open);
    if (open) {
      refreshSpotifyAuxiliary();
    }
  }

  function showError(msg) {
    if (!msg) {
      el.errorBanner.classList.add("hidden");
      el.errorText.textContent = "";
      return;
    }
    el.errorText.textContent = msg;
    el.errorBanner.classList.remove("hidden");
  }

  async function apiJson(url, options) {
    const resp = await fetch(url, options);
    const data = await resp.json().catch(() => ({}));
    if (!resp.ok) {
      const detailMsg =
        typeof data.detail === "string"
          ? data.detail
          : data.detail && data.detail.message;
      const msg = detailMsg || data.message || `Request failed (${resp.status})`;
      throw new Error(msg);
    }
    return data;
  }

  function renderPlayback() {
    const pb = state.playback;
    const isPlaying = Boolean(pb && pb.is_playing);
    const item = pb && pb.item;
    const device = pb && pb.device;

    el.miniPlayIcon.textContent = isPlaying ? "❚❚" : "▶";
    el.btnPlayPause.textContent = isPlaying ? "❚❚" : "▶";

    if (item) {
      const artists = (item.artists || []).map((a) => a.name).join(", ");
      const images = (item.album && item.album.images) || [];
      const artUrl = images.length ? images[images.length - 1].url || images[0].url : "";

      el.miniTrack.textContent = item.name || "Spotify";
      el.miniArtist.textContent = artists || "Playing";
      el.drawerTrack.textContent = item.name || "Unknown Track";
      el.drawerArtist.textContent = artists || "";
      if (artUrl) el.drawerArt.src = artUrl;

      const duration = item.duration_ms || 0;
      const progress = pb.progress_ms || 0;
      el.timeElapsed.textContent = formatMs(progress);
      el.timeTotal.textContent = formatMs(duration);
      if (!state.seeking && duration > 0) {
        el.seekSlider.max = String(duration);
        el.seekSlider.value = String(Math.min(progress, duration));
      }
    } else {
      el.miniTrack.textContent = "Spotify";
      el.miniArtist.textContent = state.config && state.config.spotify.authenticated ? "Paused / Idle" : "Tap to setup";
      el.drawerTrack.textContent = "Nothing Playing";
      el.drawerArtist.textContent = "Open Spotify on any device or pick a playlist below";
      el.timeElapsed.textContent = "0:00";
      el.timeTotal.textContent = "0:00";
      el.seekSlider.value = "0";
    }

    if (device) {
      if (device.id) state.selectedDeviceId = device.id;
      if (device.name) state.selectedCastName = device.name;
    }

    if (device && typeof device.volume_percent === "number" && !state.adjustingVolume) {
      el.volumeSlider.value = String(device.volume_percent);
      el.volumeValue.textContent = `${device.volume_percent}%`;
    }
  }

  function renderDevices() {
    el.deviceChips.innerHTML = "";
    if (!state.devices.length) {
      const span = document.createElement("span");
      span.className = "control-label";
      span.textContent = "No Spotify or Cast speakers found";
      el.deviceChips.appendChild(span);
      return;
    }
    state.devices.forEach((dev) => {
      const btn = document.createElement("button");
      btn.type = "button";
      const isSelected = Boolean(
        dev.is_active ||
          (dev.id && dev.id === state.selectedDeviceId) ||
          (!dev.id && dev.cast_name && dev.cast_name === state.selectedCastName)
      );
      const isWaking = Boolean(state.wakingName && state.wakingName === dev.name);
      btn.className = `chip-btn${isSelected ? " active" : ""}${dev.needs_wake ? " idle-cast" : ""}`;
      const prefix = dev.is_group ? "♫ " : dev.needs_wake ? "● " : "";
      btn.textContent = isWaking ? `Checking ${dev.name}...` : `${prefix}${dev.name}`;
      btn.disabled = isWaking;
      btn.addEventListener("click", async () => {
        try {
          showError("");
          let targetId = dev.id || null;
          const targetName = dev.cast_name || dev.name || null;

          if (!targetId && dev.needs_wake) {
            state.wakingName = dev.name;
            renderDevices();
            const refreshed = await apiJson("/api/spotify/devices");
            state.devices = refreshed.devices || [];
            const match = state.devices.find(
              (d) => d.id && (d.name || "").toLowerCase() === (targetName || "").toLowerCase()
            );
            state.wakingName = null;
            if (!match) {
              state.selectedDeviceId = null;
              state.selectedCastName = targetName;
              renderDevices();
              showError(
                `${dev.name} is asleep for Spotify Connect. Say "Hey Google, play Spotify on ${dev.name}" (or pick it once in the Spotify app) to wake it—then all controls and playlists here will work.`
              );
              return;
            }
            targetId = match.id;
          }

          state.selectedDeviceId = targetId;
          state.selectedCastName = targetName;
          renderDevices();

          const res = await apiJson("/api/spotify/transfer", {
            method: "POST",
            headers: { "Content-Type": "application/json" },
            body: JSON.stringify({
              device_id: targetId,
              cast_name: targetName,
              play: true,
            }),
          });
          if (res.device_id) {
            state.selectedDeviceId = res.device_id;
          }
          await refreshSpotifyPlayback();
          await refreshSpotifyAuxiliary();
        } catch (err) {
          state.wakingName = null;
          renderDevices();
          showError(err.message);
        }
      });
      el.deviceChips.appendChild(btn);
    });
  }

  function renderPlaylists() {
    el.playlistChips.innerHTML = "";
    state.playlists.forEach((pl) => {
      const btn = document.createElement("button");
      btn.type = "button";
      btn.className = "chip-btn";
      btn.textContent = pl.name;
      btn.addEventListener("click", async () => {
        try {
          showError("");
          const body = { context_uri: pl.uri };
          if (state.selectedDeviceId) body.device_id = state.selectedDeviceId;
          else if (state.selectedCastName) body.cast_name = state.selectedCastName;
          const res = await apiJson("/api/spotify/play", {
            method: "POST",
            headers: { "Content-Type": "application/json" },
            body: JSON.stringify(body),
          });
          if (res.device_id) state.selectedDeviceId = res.device_id;
          await refreshSpotifyPlayback();
          await refreshSpotifyAuxiliary();
        } catch (err) {
          showError(err.message);
        }
      });
      el.playlistChips.appendChild(btn);
    });
  }

  async function refreshSpotifyPlayback() {
    if (!state.config) return;
    if (!state.config.spotify.authenticated) {
      try {
        const st = await apiJson("/api/spotify/status");
        state.config.spotify.configured = Boolean(st.configured);
        state.config.spotify.authenticated = Boolean(st.authenticated);
      } catch (_) {
        // Ignore transient errors
      }
      if (!state.config.spotify.authenticated) {
        el.unlinkedBanner.classList.remove("hidden");
        el.controlsBody.classList.add("hidden");
        renderPlayback();
        return;
      }
      refreshSpotifyAuxiliary();
    }
    el.unlinkedBanner.classList.add("hidden");
    el.controlsBody.classList.remove("hidden");
    try {
      state.playback = await apiJson("/api/spotify/playback");
      if (state.playback && state.playback.is_playing) {
        showError("");
      }
      renderPlayback();
    } catch (_) {
      // Avoid flashing transient poll errors over active notifications
    }
  }

  async function refreshSpotifyAuxiliary() {
    if (!state.config || !state.config.spotify.authenticated) return;
    try {
      const [devRes, plRes] = await Promise.all([
        apiJson("/api/spotify/devices"),
        apiJson("/api/spotify/playlists"),
      ]);
      state.devices = devRes.devices || [];
      state.playlists = plRes.playlists || [];
      renderDevices();
      renderPlaylists();
    } catch (_) {
      // Non-fatal
    }
  }

  async function togglePlayPause() {
    if (!state.config || !state.config.spotify.authenticated) {
      setDrawerOpen(true);
      return;
    }
    try {
      showError("");
      const isPlaying = Boolean(state.playback && state.playback.is_playing);
      const body = {};
      if (!isPlaying) {
        if (state.selectedDeviceId) body.device_id = state.selectedDeviceId;
        else if (state.selectedCastName) body.cast_name = state.selectedCastName;
      }
      const res = await apiJson(isPlaying ? "/api/spotify/pause" : "/api/spotify/play", {
        method: "POST",
        headers: { "Content-Type": "application/json" },
        body: JSON.stringify(body),
      });
      if (res.device_id) state.selectedDeviceId = res.device_id;
      await refreshSpotifyPlayback();
    } catch (err) {
      showError(err.message);
      setDrawerOpen(true);
    }
  }

  function wireEvents() {
    el.btnBack.addEventListener("click", () => {
      try {
        el.frame.contentWindow.history.back();
      } catch (_) {
        navigateFrame(state.activePath);
      }
    });

    el.btnReload.addEventListener("click", () => {
      el.frame.src = el.frame.src;
    });

    el.btnSleep.addEventListener("click", () => enterSleep(true));

    ["pointerdown", "click"].forEach((evtName) => {
      el.sleepOverlay.addEventListener(evtName, (e) => {
        e.preventDefault();
        e.stopPropagation();
        exitSleep(true);
      });
    });

    el.btnDockCollapse.addEventListener("click", () => {
      el.dock.classList.add("hidden");
      el.dockRestoreBtn.classList.remove("hidden");
    });

    el.dockRestoreBtn.addEventListener("click", () => {
      el.dockRestoreBtn.classList.add("hidden");
      el.dock.classList.remove("hidden");
    });

    el.btnExpandSpotify.addEventListener("click", () => setDrawerOpen(true));
    el.btnMinimizeSpotify.addEventListener("click", () => setDrawerOpen(false));
    el.btnDismissError.addEventListener("click", () => showError(""));
    el.backdrop.addEventListener("click", () => setDrawerOpen(false));

    el.btnMiniPlay.addEventListener("click", togglePlayPause);
    el.btnPlayPause.addEventListener("click", togglePlayPause);

    el.btnPrev.addEventListener("click", async () => {
      try {
        showError("");
        await apiJson("/api/spotify/previous", { method: "POST" });
        await refreshSpotifyPlayback();
      } catch (err) {
        showError(err.message);
      }
    });

    el.btnNext.addEventListener("click", async () => {
      try {
        showError("");
        await apiJson("/api/spotify/next", { method: "POST" });
        await refreshSpotifyPlayback();
      } catch (err) {
        showError(err.message);
      }
    });

    el.seekSlider.addEventListener("input", () => {
      state.seeking = true;
      el.timeElapsed.textContent = formatMs(Number(el.seekSlider.value));
    });

    el.seekSlider.addEventListener("change", async () => {
      state.seeking = false;
      try {
        await apiJson("/api/spotify/seek", {
          method: "POST",
          headers: { "Content-Type": "application/json" },
          body: JSON.stringify({ position_ms: Number(el.seekSlider.value) }),
        });
        await refreshSpotifyPlayback();
      } catch (err) {
        showError(err.message);
      }
    });

    el.volumeSlider.addEventListener("input", () => {
      state.adjustingVolume = true;
      el.volumeValue.textContent = `${el.volumeSlider.value}%`;
    });

    el.volumeSlider.addEventListener("change", async () => {
      state.adjustingVolume = false;
      try {
        await apiJson("/api/spotify/volume", {
          method: "POST",
          headers: { "Content-Type": "application/json" },
          body: JSON.stringify({ volume_percent: Number(el.volumeSlider.value) }),
        });
      } catch (err) {
        showError(err.message);
      }
    });
  }

  function sendDebugLog(payload) {
    try {
      fetch("/api/debug-log", {
        method: "POST",
        headers: { "Content-Type": "application/json" },
        body: JSON.stringify(payload),
      }).catch(() => {});
    } catch (_) {
      // Ignore logging errors
    }
  }

  function installTouchTelemetry() {
    let lastEventAt = 0;
    ["touchstart", "pointerdown", "click"].forEach((evtName) => {
      window.addEventListener(
        evtName,
        (e) => {
          const now = Date.now();
          if (evtName !== "click" && now - lastEventAt < 150) return;
          lastEventAt = now;
          const target =
            e.target && (e.target.id || e.target.className || e.target.tagName);
          sendDebugLog({
            event: evtName,
            target: target ? String(target).slice(0, 60) : null,
          });
        },
        true
      );
    });
  }

  async function init() {
    sendDebugLog({
      event: "boot",
      ua: navigator.userAgent,
      w: window.innerWidth,
      h: window.innerHeight,
      maxTouchPoints: navigator.maxTouchPoints || 0,
      hasTouch: "ontouchstart" in window,
    });

    wireEvents();
    const cfg = await apiJson("/api/client-config");
    state.config = cfg;
    if (cfg.sleeping) {
      enterSleep(false);
    } else {
      navigateFrame(cfg.default_path || "/");
    }

    if (window.NestCastKeepAlive) {
      window.NestCastKeepAlive.start(cfg.keepalive);
    }

    await refreshSpotifyPlayback();
    const pollSec = Math.max(2, (cfg.spotify && cfg.spotify.poll_interval_seconds) || 5);
    state.spotifyPollTimer = window.setInterval(refreshSpotifyPlayback, pollSec * 1000);
  }

  init().catch((err) => {
    console.error("NestCast shell initialization error:", err);
  });
})();

/*
 * In-page keep-alive for Google Nest Hub / Chromecast (CrKey).
 * Modeled on swiergot/ha-catt-fix + Google CAF CastReceiverOptions.disableIdleTimeout.
 */
(function () {
  "use strict";

  const CAF_SDK_URL =
    "https://www.gstatic.com/cast/sdk/libs/caf_receiver/v3/cast_receiver_framework.js";
  const DUMMY_IMAGE_URL =
    "data:image/png;base64,iVBORw0KGgoAAAANSUhEUgAAAAEAAAABCAQAAAC1HAwCAAAAC0lEQVR42mNkYAAAAAYAAjCB0C8AAAAASUVORK5CYII=";

  let wakeLock = null;
  let heartbeatTimer = null;
  let dummyTimer = null;

  function isCastBrowser(forceEnable) {
    if (forceEnable) return true;
    const ua = navigator.userAgent || "";
    return ua.includes("CrKey") || ua.includes("Chromecast");
  }

  function loadScript(src) {
    return new Promise((resolve, reject) => {
      const existing = document.querySelector(`script[src="${src}"]`);
      if (existing) {
        resolve();
        return;
      }
      const script = document.createElement("script");
      script.src = src;
      script.async = true;
      script.onload = () => resolve();
      script.onerror = (err) => reject(err);
      document.head.appendChild(script);
    });
  }

  async function requestWakeLock() {
    if (!("wakeLock" in navigator) || document.hidden) return;
    try {
      wakeLock = await navigator.wakeLock.request("screen");
    } catch (_) {
      // Ignore if device or browser rejects screen wake lock
    }
  }

  function triggerDummyMedia(context) {
    try {
      if (!context || !window.cast || !window.cast.framework) return;
      const playerManager = context.getPlayerManager();
      if (!playerManager) return;
      const mediaInfo = new window.cast.framework.messages.MediaInformation();
      mediaInfo.contentId = DUMMY_IMAGE_URL;
      mediaInfo.contentType = "image/png";
      mediaInfo.streamType = window.cast.framework.messages.StreamType.NONE;
      const metadata =
        new window.cast.framework.messages.GenericMediaMetadata();
      metadata.title = "NestCast KeepAlive";
      mediaInfo.metadata = metadata;

      const loadRequest =
        new window.cast.framework.messages.LoadRequestData();
      loadRequest.media = mediaInfo;
      loadRequest.autoplay = true;
      playerManager.load(loadRequest).catch(() => {});
    } catch (_) {
      // Non-fatal: some DashCast contexts drop receiver bridge
    }
  }

  async function initCafKeepAlive(config) {
    try {
      await loadScript(CAF_SDK_URL);
      if (!window.cast || !window.cast.framework) return;

      const options = new window.cast.framework.CastReceiverOptions();
      options.disableIdleTimeout = true;

      const uiConfig =
        window.cast.framework.ui && window.cast.framework.ui.UiConfig
          ? new window.cast.framework.ui.UiConfig()
          : {};
      uiConfig.touchScreenOptimizedApp = true;
      options.uiConfig = uiConfig;

      const context =
        window.cast.framework.CastReceiverContext.getInstance();
      context.start(options);

      if (config && config.dummy_media === true) {
        triggerDummyMedia(context);
        const intervalMs =
          Math.max(60, config.dummy_interval_seconds || 480) * 1000;
        dummyTimer = window.setInterval(
          () => triggerDummyMedia(context),
          intervalMs
        );
      }
    } catch (_) {
      // Safe no-op on normal desktop browsers or if gstatic is unreachable
    }
  }

  async function sendBackendHeartbeat() {
    try {
      await fetch("/api/heartbeat", {
        method: "POST",
        headers: { "Content-Type": "application/json" },
        body: JSON.stringify({ ts: Date.now() }),
      });
    } catch (_) {
      // Ignore transient network errors
    }
  }

  window.NestCastKeepAlive = {
    start(config) {
      if (!config || !config.enabled) return;

      if (heartbeatTimer) window.clearInterval(heartbeatTimer);
      sendBackendHeartbeat();
      heartbeatTimer = window.setInterval(sendBackendHeartbeat, 30000);

      if (!isCastBrowser(Boolean(config.force_enable))) {
        return;
      }

      requestWakeLock();
      document.addEventListener("visibilitychange", () => {
        if (!document.hidden && wakeLock === null) {
          requestWakeLock();
        }
      });

      if (config.caf_enabled) {
        initCafKeepAlive(config);
      }
    },
  };
})();

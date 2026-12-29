const stageEl = document.getElementById("stage");
const layers = [document.getElementById("layerA"), document.getElementById("layerB")];
const idleEl = document.getElementById("idle");
let activeIdx = 0;
let wanted = null;
let currentImageId = null;
let nightDimEnabled = true;
let eventSource = null;
let reconnectTimer = null;

function updateNightDim() {
  const hour = new Date().getHours();
  const isNight = hour >= 21 || hour < 7;
  stageEl.classList.toggle("night-dim", Boolean(nightDimEnabled && isNight));
}

function applyState(payload) {
  if (payload && typeof payload.night_dim_enabled === "boolean") {
    nightDimEnabled = payload.night_dim_enabled;
    updateNightDim();
  }
  wanted = payload?.image_id;
  if (!payload || !payload.active || !payload.image_url) {
    currentImageId = null;
    layers[0].classList.remove("visible");
    layers[1].classList.remove("visible");
    idleEl.classList.remove("hidden");
    return;
  }

  if (payload.image_id === currentImageId) {
    return;
  }

  const nextIdx = 1 - activeIdx;
  const nextLayer = layers[nextIdx];
  const prevLayer = layers[activeIdx];
  const preloader = new Image();

  preloader.onload = () => {
    if (wanted !== payload.image_id) return;
    nextLayer.src = payload.image_url;
    requestAnimationFrame(() => {
      if (wanted !== payload.image_id) return;
      nextLayer.classList.add("visible");
      prevLayer.classList.remove("visible");
      idleEl.classList.add("hidden");
      activeIdx = nextIdx;
      currentImageId = payload.image_id;
    });
  };
  preloader.src = payload.image_url;
}

async function pollCurrent() {
  try {
    const res = await fetch("/api/tv/current", { cache: "no-store" });
    if (res.ok) {
      applyState(await res.json());
    }
  } catch (_) {}
}

function connectSSE() {
  if (eventSource) {
    try { eventSource.close(); } catch (_) {}
  }
  eventSource = new EventSource("/api/tv/events");
  eventSource.onmessage = (ev) => {
    try {
      applyState(JSON.parse(ev.data));
    } catch (_) {}
  };
  eventSource.onerror = () => {
    try { eventSource.close(); } catch (_) {}
    if (!reconnectTimer) {
      reconnectTimer = setTimeout(() => {
        reconnectTimer = null;
        connectSSE();
      }, 4000);
    }
  };
}

async function requestWakeLock() {
  try {
    if ("wakeLock" in navigator) {
      await navigator.wakeLock.request("screen");
    }
  } catch (_) {}
}

function toggleFullscreen() {
  if (!document.fullscreenElement) {
    document.documentElement.requestFullscreen?.().catch(() => {});
  } else {
    document.exitFullscreen?.().catch(() => {});
  }
}

stageEl.addEventListener("dblclick", toggleFullscreen);
document.addEventListener("keydown", (e) => {
  if (e.key === "f" || e.key === "F" || e.key === "Enter") {
    toggleFullscreen();
  }
});
document.addEventListener("visibilitychange", () => {
  if (document.visibilityState === "visible") {
    requestWakeLock();
    pollCurrent();
  }
});

updateNightDim();
pollCurrent();
connectSSE();
setInterval(pollCurrent, 30000);
setInterval(updateNightDim, 60000);
requestWakeLock();

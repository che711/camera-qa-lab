// Recording the video inside the player page. webrtc.py injects this file before the page loads.
//
// The player itself is not changed: every WebRTC connection it makes is remembered, and the frames
// are taken from the video track already decoded, exactly when the <video> tag gets them too. The
// <video> event requestVideoFrameCallback did not work out: it does not fire for every frame.
(() => {
  const JPEG_QUALITY = 0.95;
  const QUEUE = 30; // frames that may wait while the page is busy; Chrome keeps one by default
  const STATS_MS = 500;

  const connections = [];
  const frames = []; // [arrival time in Unix ms, promise of a JPEG]
  let stopped = false;

  async function read(track) {
    const canvas = new OffscreenCanvas(1, 1);
    const picture = canvas.getContext("2d", { willReadFrequently: true });
    const processor = new MediaStreamTrackProcessor({ track, maxBufferSize: QUEUE });
    const reader = processor.readable.getReader();
    while (!stopped) {
      const { value: frame, done } = await reader.read();
      if (done) return;
      const arrived = performance.timeOrigin + performance.now();
      if (!stopped) {
        if (canvas.width !== frame.displayWidth || canvas.height !== frame.displayHeight) {
          canvas.width = frame.displayWidth;
          canvas.height = frame.displayHeight;
        }
        picture.drawImage(frame, 0, 0);
        frames.push([arrived, canvas.convertToBlob({ type: "image/jpeg", quality: JPEG_QUALITY })]);
      }
      frame.close();
    }
  }

  const Connection = window.RTCPeerConnection;
  window.RTCPeerConnection = class extends Connection {
    constructor(...args) {
      super(...args);
      connections.push(this);
      this.addEventListener("track", ({ track }) => track.kind === "video" && read(track));
    }
  };

  function base64(blob) {
    return new Promise((resolve, reject) => {
      const file = new FileReader();
      file.onload = () => resolve(file.result.slice(file.result.indexOf(",") + 1));
      file.onerror = () => reject(file.error);
      file.readAsDataURL(blob);
    });
  }

  // Video reception as the browser reports it, the last entry of every connection. Updated all the
  // time: getStats() of a closed connection is already empty. Connections that brought no video are
  // left out: the player opens them while the stream is not on the server yet.
  const received = new Map();

  async function updateStats() {
    for (const connection of connections) {
      const report = await connection.getStats();
      for (const stats of report.values()) {
        if (stats.type === "inbound-rtp" && stats.kind === "video" && stats.framesDecoded) {
          received.set(connection, { ...stats, codec: report.get(stats.codecId)?.mimeType });
        }
      }
    }
  }
  setInterval(updateStats, STATS_MS);

  window.recorder = {
    started: () => frames.length > 0,
    async stop() {
      stopped = true;
      await updateStats();
      const saved = frames.map(async ([arrived, jpeg]) => [arrived, await base64(await jpeg)]);
      return { frames: await Promise.all(saved), stats: [...received.values()] };
    },
  };
})();

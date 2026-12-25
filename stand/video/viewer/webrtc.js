// Запись видео внутри страницы плеера. webrtc.py вставляет этот файл до загрузки страницы.
//
// Сам плеер не меняется: каждое его соединение WebRTC запоминается, а кадры берутся из видеодорожки
// уже раскодированными, ровно тогда, когда их получает и тег <video>. Событие <video>
// requestVideoFrameCallback не подошло: оно срабатывает не на каждый кадр.
(() => {
  const JPEG_QUALITY = 0.95;
  const QUEUE = 30; // кадров подождёт, если страница занята; по умолчанию Chrome хранит один
  const STATS_MS = 500;

  const connections = [];
  const frames = []; // [время прихода в мс Unix, обещание JPEG]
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

  // Приём видео по данным браузера, последняя запись каждого соединения. Обновляется всё время:
  // у закрытого соединения getStats() уже пуст. Соединения, по которым видео не пришло, сюда не
  // попадают: плеер открывает их, пока поток ещё не появился на сервере.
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

// The voice window (FR-A1, FR-A3 to FR-A7). Every piece of text is added with textContent, so replies can never
// become markup; links are made only to https:// pages and /artifacts/ reports.
"use strict";

(() => {
  const config = JSON.parse(document.getElementById("config").textContent);
  const $ = (id) => document.getElementById(id);
  const transcript = $("transcript");
  const dial = $("dial");
  const ring = $("ring");
  const hint = $("hint");
  const quick = $("quick");
  const typed = $("typed");
  const voice = $("voice");
  const handsfree = $("handsfree");
  const reduceMotion = window.matchMedia("(prefers-reduced-motion: reduce)").matches;

  const ENDPOINT = { calibrateMs: 300, quietMs: 1200, noSpeechMs: 7000, maxMs: 30000, checkMs: 50 };
  const BARGE_IN = { window: 8, needed: 5, kokoro: 0.035, system: 0.08 };
  const MIC = { echoCancellation: true, noiseSuppression: false, autoGainControl: false };
  const INLINE = /\[([^\]]+)\]\(([^)\s]+)\)|\*\*(.+?)\*\*|`([^`]+)`|(https:\/\/[^\s<>()]+)/g;
  const REPORT = /^\/artifacts\/[A-Za-z0-9_][A-Za-z0-9_.-]*\.md$/;

  let state = config.state || {};
  let lastEvent = config.after || 0;
  let spokenLast = false;
  let micUsed = false;
  let speaking = null;
  let listening = null;
  let handsFree = null;
  let polling = true;
  let context = null;

  function setMode(mode, text) {
    document.body.dataset.state = mode;
    hint.textContent = text;
  }

  function idle(text) {
    const fallback = state.speech ? "Tap to talk, or press Space." : "Type below. Speech recognition isn't set up.";
    setMode("idle", text || fallback);
  }

  // Talking to the Mac ---------------------------------------------------------------------------------------------
  function api(path, options = {}) {
    const headers = Object.assign({ "X-Assistant-Token": config.token }, options.headers || {});
    return fetch(path, Object.assign({}, options, { headers, credentials: "same-origin", cache: "no-store" }));
  }

  async function reason(response) {
    try {
      const body = await response.json();
      return body.error || response.statusText;
    } catch {
      return response.statusText;
    }
  }

  async function postJson(path, body) {
    const response = await api(path, {
      method: "POST", headers: { "Content-Type": "application/json" }, body: JSON.stringify(body),
    });
    if (!response.ok) throw await macError(response);
    return response.json();
  }

  // An answer from the Mac that says something went wrong, as opposed to not reaching the Mac at all.
  async function macError(response) {
    const error = new Error(await reason(response));
    error.fromMac = true;
    return error;
  }

  // Showing replies (FR-A4) ----------------------------------------------------------------------------------------
  function safeUrl(url) {
    return url.startsWith("https://") || REPORT.test(url);
  }

  function link(label, url) {
    const anchor = document.createElement("a");
    anchor.textContent = label;
    anchor.href = url;
    if (url.startsWith("https://")) {
      anchor.target = "_blank";
      anchor.rel = "noopener noreferrer";
    }
    return anchor;
  }

  function inline(parent, text) {
    let last = 0;
    for (const found of text.matchAll(INLINE)) {
      parent.append(text.slice(last, found.index));
      if (found[1] !== undefined) {
        parent.append(safeUrl(found[2]) ? link(found[1], found[2]) : found[0]);
      } else if (found[3] !== undefined) {
        const strong = document.createElement("strong");
        strong.textContent = found[3];
        parent.append(strong);
      } else if (found[4] !== undefined) {
        const code = document.createElement("code");
        code.textContent = found[4];
        parent.append(code);
      } else {
        let url = found[5];
        let tail = "";
        while (/[.,;:!?]$/.test(url)) {
          tail = url.slice(-1) + tail;
          url = url.slice(0, -1);
        }
        parent.append(link(url, url), tail);
      }
      last = found.index + found[0].length;
    }
    parent.append(text.slice(last));
  }

  function renderShow(text) {
    const box = document.createElement("div");
    box.className = "show";
    let list = null;
    let paragraph = null;
    for (const raw of text.split("\n")) {
      const line = raw.trimEnd();
      if (line.startsWith("- ")) {
        paragraph = null;
        if (!list) {
          list = document.createElement("ul");
          box.append(list);
        }
        const item = document.createElement("li");
        inline(item, line.slice(2));
        list.append(item);
      } else if (!line.trim()) {
        list = null;
        paragraph = null;
      } else {
        list = null;
        if (paragraph) {
          paragraph.append(document.createElement("br"));
        } else {
          paragraph = document.createElement("p");
          box.append(paragraph);
        }
        inline(paragraph, line);
      }
    }
    return box;
  }

  function addLine(who, say, show) {
    const item = document.createElement("li");
    item.className = who;
    if (who === "you") {
      item.textContent = say;
    } else {
      const words = document.createElement("p");
      words.className = "say";
      words.textContent = say || "";
      item.append(words);
      if (show && show.trim() && show.trim() !== (say || "").trim()) item.append(renderShow(show));
    }
    transcript.append(item);
    item.scrollIntoView({ block: "end", behavior: reduceMotion ? "auto" : "smooth" });
    return item;
  }

  function updateQuick() {
    quick.replaceChildren();
    const labels = state.confirming ? ["Yes", "No"] : state.answering ? ["Skip", "Undo", "Stop"] : [];
    for (const label of labels) {
      const button = document.createElement("button");
      button.type = "button";
      button.textContent = label;
      button.addEventListener("click", () => send(label));
      quick.append(button);
    }
    quick.hidden = labels.length === 0;
  }

  // The conversation ------------------------------------------------------------------------------------------------
  async function send(text) {
    stopSpeaking();
    if (listening) listening.cancel();
    spokenLast = false;
    addLine("you", text);
    setMode("thinking", "Thinking…");
    try {
      await present(await postJson("/api/say", { text }));
    } catch (error) {
      failed(error);
    }
  }

  async function present(result) {
    state = result.state || state;
    updateQuick();
    const replies = result.replies || [];
    for (const reply of replies) addLine("assistant", reply.say, reply.show);
    const words = replies.map((reply) => reply.say).filter(Boolean).join(" ");
    if (words && config.speak && (await speak(words))) return;
    const last = replies[replies.length - 1];
    if (last && last.follow_up && spokenLast && config.follow_up && state.speech) {
      listen(config.follow_up_seconds * 1000);
      return;
    }
    idle();
  }

  function failed(error) {
    if (error && error.fromMac) addLine("assistant", String(error.message));
    else addLine("assistant", "I couldn't reach the Mac.", String((error && error.message) || error));
    idle();
  }

  // Speaking (FR-A3, FR-A6) ----------------------------------------------------------------------------------------
  function sentences(text) {
    const parts = text.match(/[^.!?]+(?:[.!?]+["')\]]*|$)/g) || [text];
    return parts.map((part) => part.trim()).filter(Boolean);
  }

  function stopSpeaking() {
    if (speaking) speaking.stop();
  }

  // Speaks ``text``; resolves to true when the owner talked over it (and listening has started).
  async function speak(text) {
    stopSpeaking();
    const parts = sentences(text);
    const session = { stopped: false, interrupted: false, finish: null };
    speaking = { session, stop: () => { session.stopped = true; halt(session); } };
    setMode("speaking", "Speaking. Talk over it, or press Esc, to stop.");
    const monitor = config.barge_in && micUsed && state.speech
      ? await watchForSpeech(() => { session.interrupted = true; session.stopped = true; halt(session); })
      : null;
    try {
      let next = state.tts && !session.stopped ? fetchVoice(parts[0]) : null;
      for (let index = 0; index < parts.length && !session.stopped; index += 1) {
        const pending = next;
        next = state.tts && index + 1 < parts.length ? fetchVoice(parts[index + 1]) : null;
        const clip = pending ? await pending : null;
        if (session.stopped) {
          if (clip) URL.revokeObjectURL(clip);
          break;
        }
        if (clip) {
          if (monitor) monitor.threshold = BARGE_IN.kokoro;
          await playClip(clip, session);
        } else {
          if (monitor) monitor.threshold = BARGE_IN.system;
          await speakWithSystem(parts[index], session);
        }
      }
      if (next) next.then((clip) => clip && URL.revokeObjectURL(clip));
    } finally {
      if (monitor) monitor.stop();
      if (speaking && speaking.session === session) speaking = null;
    }
    if (session.interrupted) listen(ENDPOINT.noSpeechMs);
    return session.interrupted;
  }

  async function fetchVoice(sentence) {
    try {
      const response = await api("/api/tts", {
        method: "POST", headers: { "Content-Type": "application/json" }, body: JSON.stringify({ text: sentence }),
      });
      if (!response.ok) return null;
      return URL.createObjectURL(await response.blob());
    } catch {
      return null;
    }
  }

  function playClip(url, session) {
    return new Promise((resolve) => {
      const done = () => {
        voice.onended = null;
        voice.onerror = null;
        session.finish = null;
        URL.revokeObjectURL(url);
        resolve();
      };
      session.finish = done;
      voice.onended = done;
      voice.onerror = done;
      voice.src = url;
      voice.play().catch(done);
    });
  }

  // The Mac's own voices, for when the natural voice isn't available. The 400 ms check stops a browser without
  // working speech synthesis from hanging the conversation.
  function speakWithSystem(text, session) {
    return new Promise((resolve) => {
      if (!("speechSynthesis" in window)) {
        resolve();
        return;
      }
      const utterance = new SpeechSynthesisUtterance(text);
      utterance.rate = config.speech_rate || 1;
      const chosen = config.voice_name && speechSynthesis.getVoices().find((item) => item.name === config.voice_name);
      if (chosen) utterance.voice = chosen;
      let started = false;
      let guard = 0;
      let limit = 0;
      const done = () => {
        clearTimeout(guard);
        clearTimeout(limit);
        session.finish = null;
        resolve();
      };
      utterance.onstart = () => { started = true; };
      utterance.onend = done;
      utterance.onerror = done;
      session.finish = () => { speechSynthesis.cancel(); done(); };
      speechSynthesis.speak(utterance);
      guard = setTimeout(() => {
        if (!started && !speechSynthesis.speaking) {
          speechSynthesis.cancel();
          done();
        }
      }, 400);
      limit = setTimeout(() => { speechSynthesis.cancel(); done(); }, 4000 + text.length * 150);
    });
  }

  function halt(session) {
    voice.pause();
    if ("speechSynthesis" in window) speechSynthesis.cancel();
    if (session.finish) session.finish();
  }

  // The microphone -------------------------------------------------------------------------------------------------
  function audioContext() {
    if (!context) context = new AudioContext();
    if (context.state === "suspended") context.resume();
    return context;
  }

  function openMic() {
    return navigator.mediaDevices.getUserMedia({ audio: MIC });
  }

  function meter(stream) {
    const input = audioContext().createMediaStreamSource(stream);
    const analyser = input.context.createAnalyser();
    analyser.fftSize = 1024;
    input.connect(analyser);
    const buffer = new Float32Array(analyser.fftSize);
    return {
      read() {
        analyser.getFloatTimeDomainData(buffer);
        let sum = 0;
        for (const value of buffer) sum += value * value;
        return Math.sqrt(sum / buffer.length);
      },
      close() { input.disconnect(); },
    };
  }

  // Barge-in: talking over a reply stops it when 5 of the last 8 checks (every 50 ms) are loud. A rolling count
  // tolerates the dips between syllables, while clicks and coughs are too short to reach it.
  async function watchForSpeech(onSpeech) {
    let stream;
    try {
      stream = await openMic();
    } catch {
      return null;
    }
    const levels = meter(stream);
    const recent = [];
    let timer = 0;
    const monitor = {
      threshold: BARGE_IN.kokoro,
      stopped: false,
      stop() {
        if (monitor.stopped) return;
        monitor.stopped = true;
        clearInterval(timer);
        levels.close();
        stream.getTracks().forEach((track) => track.stop());
      },
    };
    timer = setInterval(() => {
      recent.push(levels.read() > monitor.threshold);
      if (recent.length > BARGE_IN.window) recent.shift();
      if (recent.filter(Boolean).length >= BARGE_IN.needed) {
        monitor.stop();
        onSpeech();
      }
    }, ENDPOINT.checkMs);
    return monitor;
  }

  function recorderOptions() {
    if (!window.MediaRecorder) return null;
    for (const type of ["audio/webm;codecs=opus", "audio/mp4", "audio/webm"]) {
      if (MediaRecorder.isTypeSupported(type)) return { mimeType: type };
    }
    return {};
  }

  // Endpointing (FR-A1): learn the room's noise for 300 ms, stop after 1.2 s of quiet once speech was heard, give up
  // after ``noSpeechMs`` with none, and never record more than 30 s.
  async function listen(noSpeechMs = ENDPOINT.noSpeechMs) {
    if (listening) return;
    stopSpeaking();
    if (!state.speech) {
      idle();
      return;
    }
    const options = recorderOptions();
    if (options === null) {
      addLine("assistant", "This browser can't record audio.", "Type instead.");
      idle();
      return;
    }
    let stream;
    try {
      stream = await openMic();
    } catch {
      addLine("assistant", "I can't use the microphone.", "Allow microphone access for this page, or type instead.");
      idle();
      return;
    }
    micUsed = true;
    const recorder = new MediaRecorder(stream, options);
    const chunks = [];
    recorder.ondataavailable = (event) => {
      if (event.data && event.data.size) chunks.push(event.data);
    };
    const levels = meter(stream);
    const started = performance.now();
    let noise = 0;
    let samples = 0;
    let heard = false;
    let lastLoud = 0;
    let finished = false;
    const finish = (keep, note) => {
      if (finished) return;
      finished = true;
      clearInterval(timer);
      listening = null;
      ring.style.setProperty("--level", "0");
      recorder.onstop = () => {
        levels.close();
        stream.getTracks().forEach((track) => track.stop());
        if (keep && chunks.length) upload(new Blob(chunks, { type: recorder.mimeType || "audio/webm" }));
        else idle(note);
      };
      recorder.stop();
    };
    setMode("listening", "Listening…");
    recorder.start();
    const timer = setInterval(() => {
      const now = performance.now();
      const elapsed = now - started;
      const value = levels.read();
      ring.style.setProperty("--level", Math.min(1, value * 10).toFixed(3));
      if (elapsed < ENDPOINT.calibrateMs) {
        noise += value;
        samples += 1;
        return;
      }
      const threshold = Math.max(0.02, (samples ? noise / samples : 0) * 3);
      if (value > threshold) {
        heard = true;
        lastLoud = now;
      }
      if (heard && now - lastLoud >= ENDPOINT.quietMs) finish(true);
      else if (!heard && elapsed - ENDPOINT.calibrateMs >= noSpeechMs) finish(false, "I didn't hear anything.");
      else if (elapsed >= ENDPOINT.maxMs) finish(heard);
    }, ENDPOINT.checkMs);
    listening = { done: () => finish(heard), cancel: () => finish(false) };
  }

  async function upload(blob) {
    spokenLast = true;
    setMode("thinking", "Thinking…");
    try {
      const response = await api("/api/audio", {
        method: "POST", headers: { "Content-Type": blob.type || "application/octet-stream" }, body: blob,
      });
      if (!response.ok) throw await macError(response);
      const result = await response.json();
      if (result.heard) addLine("you", result.heard);
      await present(result);
    } catch (error) {
      failed(error);
    }
  }

  function talk() {
    if (listening) {
      listening.done();
      return;
    }
    stopSpeaking();
    listen();
  }

  // Hands-free (FR-A7): half-second chunks of 16 kHz audio go to the Mac, which listens for the wake phrase.
  async function startHandsFree() {
    if (!state.wake) {
      handsfree.checked = false;
      addLine("assistant", "Hands-free listening isn't set up on the Mac.",
        "Turn on voice.wake_word in assistant.yaml, then run `assistant doctor`.");
      return;
    }
    let stream;
    try {
      stream = await openMic();
    } catch {
      handsfree.checked = false;
      return;
    }
    const wakeContext = new AudioContext({ sampleRate: 16000 });
    await wakeContext.audioWorklet.addModule("/wake-worklet.js");
    const input = wakeContext.createMediaStreamSource(stream);
    const node = new AudioWorkletNode(wakeContext, "pcm16", { numberOfOutputs: 0, processorOptions: { chunk: 8000 } });
    const session = crypto.randomUUID();
    let queue = Promise.resolve();
    node.port.onmessage = (event) => {
      if (listening || speaking) return;
      queue = queue.then(() => sendChunk(event.data, session)).catch(() => {});
    };
    input.connect(node);
    handsFree = {
      stop() {
        node.port.onmessage = null;
        input.disconnect();
        stream.getTracks().forEach((track) => track.stop());
        wakeContext.close();
      },
    };
    micUsed = true;
    document.body.dataset.mic = "on";
  }

  async function sendChunk(pcm, session) {
    const response = await api("/api/wake", {
      method: "POST", headers: { "Content-Type": "application/octet-stream", "X-Session": session }, body: pcm,
    });
    if (response.status === 404) {
      stopHandsFree();
      return;
    }
    if (!response.ok) return;
    const result = await response.json();
    if (result.wake && !listening && !speaking) {
      chime();
      listen();
    }
  }

  function stopHandsFree() {
    if (handsFree) handsFree.stop();
    handsFree = null;
    handsfree.checked = false;
    delete document.body.dataset.mic;
  }

  function chime() {
    const ctx = audioContext();
    const tone = ctx.createOscillator();
    const gain = ctx.createGain();
    const now = ctx.currentTime;
    tone.frequency.value = 880;
    gain.gain.setValueAtTime(0.0001, now);
    gain.gain.exponentialRampToValueAtTime(0.2, now + 0.02);
    gain.gain.exponentialRampToValueAtTime(0.0001, now + 0.25);
    tone.connect(gain).connect(ctx.destination);
    tone.start(now);
    tone.stop(now + 0.3);
  }

  // News from the Mac: finished tasks, notifications, the brief. Only events after the window opened are shown.
  async function poll() {
    if (!polling) return;
    try {
      const response = await api(`/api/events?after=${lastEvent}`);
      if (response.status === 401) {
        polling = false;
        idle("The assistant restarted. Reload this page.");
        return;
      }
      if (response.ok) {
        const data = await response.json();
        for (const event of data.events) {
          lastEvent = Math.max(lastEvent, event.id);
          if (!speaking && !listening && document.body.dataset.state === "idle") await present({ replies: [event] });
          else addLine("assistant", event.say, event.show);
        }
      }
    } catch {
      // The Mac may be asleep or restarting; the next poll tries again.
    }
    setTimeout(poll, 2000);
  }

  // Live conversation: the microphone streams to the Mac, and PersonaPlex answers while you speak. Actions are
  // handed to the assistant on the Mac, which takes the floor, answers, and hands it back.
  let live = null;

  async function startLive() {
    if (live) return;
    stopSpeaking();
    if (listening) listening.cancel();
    if (handsFree) {
      $("handsfree").checked = false;
      handsFree.stop();
      handsFree = null;
    }
    setMode("thinking", "Starting the conversation…");
    try {
      const stream = await navigator.mediaDevices.getUserMedia({
        audio: { echoCancellation: true, noiseSuppression: true, autoGainControl: true, channelCount: 1 },
      });
      const context = new AudioContext({ sampleRate: 24000 });
      await context.audioWorklet.addModule("/duplex-worklet.js");
      const capture = new AudioWorkletNode(context, "duplex-capture");
      const player = new AudioWorkletNode(context, "duplex-player", { outputChannelCount: [1] });
      context.createMediaStreamSource(stream).connect(capture);
      player.connect(context.destination);
      const scheme = location.protocol === "https:" ? "wss://" : "ws://";
      const socket = new WebSocket(scheme + location.host + "/api/duplex", ["assistant", config.token]);
      socket.binaryType = "arraybuffer";
      live = { stream, context, socket, player, started: false, line: null };
      capture.port.onmessage = (event) => {
        if (live && live.started && socket.readyState === WebSocket.OPEN) socket.send(event.data);
      };
      socket.onmessage = (event) => liveMessage(event.data);
      socket.onclose = () => stopLive(false);
    } catch (error) {
      addLine("assistant", "Live conversation couldn't start.", String((error && error.message) || error));
      stopLive(false);
    }
  }

  function liveMessage(data) {
    if (!live) return;
    if (data instanceof ArrayBuffer) {
      live.player.port.postMessage(data, [data]);
      return;
    }
    const message = JSON.parse(data);
    if (message.type === "loading") {
      setMode("thinking", `Getting ${message.persona || "the conversation"} ready…`);
    } else if (message.type === "started") {
      live.started = true;
      setMode("listening", "Live: just talk.");
    } else if (message.type === "text") {
      if (!live.line) live.line = addLine("assistant", "");
      live.line.querySelector(".say").textContent += message.delta;
    } else if (message.type === "hold") {
      live.player.port.postMessage({ clear: true });
      live.line = null;
    } else if (message.type === "handoff") {
      addLine("you", message.heard);
      for (const reply of message.replies) addLine("assistant", reply.say, reply.show);
      if (!message.voiced && "speechSynthesis" in window) {
        for (const reply of message.replies) speechSynthesis.speak(new SpeechSynthesisUtterance(reply.say));
      }
    } else if (message.type === "resume") {
      live.line = null;
    } else if (message.type === "notice" || message.type === "error") {
      addLine("assistant", message.message);
    } else if (message.type === "ended") {
      stopLive(false);
    }
  }

  function stopLive(tell = true) {
    if (!live) return;
    const ending = live;
    live = null;
    if (tell && ending.socket.readyState === WebSocket.OPEN) ending.socket.send(JSON.stringify({ type: "stop" }));
    try {
      ending.socket.close();
    } catch {
      // already closed
    }
    ending.stream.getTracks().forEach((track) => track.stop());
    ending.context.close();
    $("converse").checked = false;
    idle();
  }

  if (config.duplex) {
    $("converselabel").hidden = false;
    $("converse").addEventListener("change", (event) => (event.target.checked ? startLive() : stopLive()));
  }

  dial.addEventListener("click", talk);
  $("typeform").addEventListener("submit", (event) => {
    event.preventDefault();
    const text = typed.value.trim();
    if (!text) return;
    typed.value = "";
    send(text);
  });
  handsfree.addEventListener("change", () => {
    if (handsfree.checked) startHandsFree();
    else stopHandsFree();
  });
  document.addEventListener("keydown", (event) => {
    if (event.key === "Escape") {
      stopSpeaking();
      if (listening) listening.cancel();
      return;
    }
    const onControl = event.target instanceof HTMLButtonElement || event.target === typed;
    if (event.code === "Space" && !event.repeat && !onControl) {
      event.preventDefault();
      talk();
    }
  });
  updateQuick();
  idle();
  setTimeout(poll, 2000);
})();

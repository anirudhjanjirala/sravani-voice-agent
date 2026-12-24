"use strict";

const statusEl = document.getElementById("status");
const bannerEl = document.getElementById("banner");
const transcriptEl = document.getElementById("transcript");
const voiceSelect = document.getElementById("voiceSelect");
const latencyEl = document.getElementById("latency");
const startBtn = document.getElementById("startBtn");
const muteBtn = document.getElementById("muteBtn");
const endBtn = document.getElementById("endBtn");

let ws = null;
let micCtx = null;
let micStream = null;
let workletNode = null;
let playCtx = null;
let playQueueTime = 0;
let activeSources = [];
let muted = false;
let callActive = false;
let silenceTimer = null;
let silencePrompts = 0;
let turnCompleteReceived = false;
let waitRequested = false;
let toolBusy = false;
let endingCall = false;
let lastBubble = { role: null, el: null, text: "" };

function setStatus(label, cls) {
  statusEl.textContent = label;
  statusEl.className = "badge " + cls;
}

function showBanner(msg) {
  if (!msg) {
    bannerEl.hidden = true;
    bannerEl.textContent = "";
    return;
  }
  bannerEl.textContent = msg;
  bannerEl.hidden = false;
}

function appendTranscript(role, chunk) {
  if (lastBubble.role === role && lastBubble.el) {
    const needsSpace = lastBubble.text && !/^[.,!?]/.test(chunk);
    lastBubble.text += (needsSpace ? " " : "") + chunk;
    lastBubble.el.textContent = lastBubble.text;
  } else {
    const row = document.createElement("div");
    row.className = "msg " + role;
    const small = document.createElement("small");
    small.textContent = role === "user" ? "You" : "Sravani";
    const p = document.createElement("p");
    p.textContent = chunk;
    row.append(small, p);
    transcriptEl.append(row);
    lastBubble = { role, el: p, text: chunk };
  }
  transcriptEl.scrollTop = transcriptEl.scrollHeight;
}

function stopPlayback(reportMetric = false) {
  const t0 = performance.now();
  const hadAudio = activeSources.length > 0;
  for (const entry of activeSources) {
    try {
      // Tiny 3 ms fade-out prevents audible click/pop during barge-in
      if (playCtx && entry.gain) {
        const now = playCtx.currentTime;
        entry.gain.gain.cancelScheduledValues(now);
        entry.gain.gain.setValueAtTime(entry.gain.gain.value, now);
        entry.gain.gain.linearRampToValueAtTime(0, now + 0.003);
        entry.src.stop(now + 0.004);
      } else {
        entry.src.stop();
      }
    } catch {}
  }
  activeSources = [];
  if (playCtx) playQueueTime = playCtx.currentTime;
  if (reportMetric && hadAudio && ws && ws.readyState === WebSocket.OPEN) {
    ws.send(JSON.stringify({
      type: "interruption_metric",
      stop_ms: Math.round(performance.now() - t0),
    }));
  }
}

function playPcm24k(arrayBuffer) {
  if (!playCtx) return;
  if (playCtx.state === "suspended") playCtx.resume().catch(() => {});
  const int16 = new Int16Array(arrayBuffer);
  if (int16.length === 0) return;

  const float32 = new Float32Array(int16.length);
  for (let i = 0; i < int16.length; i++) {
    float32[i] = Math.max(-1, Math.min(1, int16[i] / 32768));
  }
  const buffer = playCtx.createBuffer(1, float32.length, 24000);
  buffer.copyToChannel(float32, 0);

  const src = playCtx.createBufferSource();
  const gain = playCtx.createGain();
  gain.gain.value = 1.0;
  src.buffer = buffer;
  src.connect(gain);
  gain.connect(playCtx.destination);

  // 40 ms jitter buffer pre-roll avoids choppy gaps without adding latency
  const now = playCtx.currentTime;
  if (playQueueTime < now + 0.04) playQueueTime = now + 0.04;
  src.start(playQueueTime);
  playQueueTime += buffer.duration;

  const entry = { src, gain };
  activeSources.push(entry);
  src.onended = () => {
    const idx = activeSources.indexOf(entry);
    if (idx >= 0) activeSources.splice(idx, 1);
    if (turnCompleteReceived && activeSources.length === 0 && callActive && !muted) {
      armSilenceTimer();
    }
  };
}

function clearSilenceTimer() {
  if (silenceTimer) {
    clearTimeout(silenceTimer);
    silenceTimer = null;
  }
}

function armSilenceTimer() {
  clearSilenceTimer();
  if (!callActive || muted || toolBusy || endingCall || activeSources.length > 0) return;
  // Balanced human phone-call patience: 10 s first check-in, 12 s before polite close
  const delayMs = waitRequested ? 25000 : silencePrompts === 0 ? 10000 : 12000;
  silenceTimer = setTimeout(() => {
    if (!callActive || muted || toolBusy || endingCall || activeSources.length > 0 || !ws || ws.readyState !== WebSocket.OPEN) return;
    silencePrompts += 1;
    waitRequested = false;
    if (silencePrompts === 1) {
      ws.send(JSON.stringify({
        type: "prompt",
        text: "Caller has been silent for 10 seconds. Ask gently once: 'Hello, line lo unnaara?'",
      }));
    } else if (silencePrompts === 2) {
      endingCall = true;
      ws.send(JSON.stringify({
        type: "prompt",
        text: "Still silent after check-in. Close gently and call end_call: 'Sare, tarvaatha call cheyandi. Bye!'",
      }));
      setTimeout(endCall, 2500);
    }
  }, delayMs);
}

async function loadConfig() {
  try {
    const r = await fetch("/api/config");
    const cfg = await r.json();
    document.getElementById("title").textContent = `${cfg.agent_name} · ${cfg.company}`;
    voiceSelect.replaceChildren();
    for (const v of cfg.voices || ["Fola"]) {
      const opt = new Option(v, v);
      if (v === cfg.default_voice) opt.selected = true;
      voiceSelect.append(opt);
    }
  } catch {
    showBanner("Could not load config from server.");
  }
}

async function startCall() {
  showBanner("");
  transcriptEl.replaceChildren();
  lastBubble = { role: null, el: null, text: "" };
  silencePrompts = 0;
  turnCompleteReceived = false;
  waitRequested = false;
  toolBusy = false;
  endingCall = false;
  muted = false;
  latencyEl.textContent = "Response: — ms";
  startBtn.disabled = true;
  voiceSelect.disabled = true;
  setStatus("Connecting", "connecting");

  try {
    micStream = await navigator.mediaDevices.getUserMedia({
      audio: {
        channelCount: 1,
        echoCancellation: true,
        noiseSuppression: true,
        autoGainControl: true,
      },
    });
  } catch (err) {
    showBanner(
      err.name === "NotAllowedError"
        ? "Microphone permission denied. Allow mic access and click Start."
        : "No microphone found or mic unavailable."
    );
    setStatus("Ready", "idle");
    startBtn.disabled = false;
    voiceSelect.disabled = false;
    return;
  }

  playCtx = new AudioContext({ sampleRate: 24000 });
  playQueueTime = playCtx.currentTime;

  const proto = location.protocol === "https:" ? "wss" : "ws";
  const voice = encodeURIComponent(voiceSelect.value || "te-in-csagent-5");
  ws = new WebSocket(`${proto}://${location.host}/ws?voice=${voice}&direction=inbound`);
  ws.binaryType = "arraybuffer";

  ws.onopen = async () => {
    callActive = true;
    muteBtn.disabled = false;
    endBtn.disabled = false;

    micCtx = new AudioContext();
    await micCtx.audioWorklet.addModule("/static/mic-worklet.js");
    const source = micCtx.createMediaStreamSource(micStream);
    workletNode = new AudioWorkletNode(micCtx, "mic-pcm16-processor");
    workletNode.port.onmessage = (event) => {
      if (!muted && ws && ws.readyState === WebSocket.OPEN) {
        // Detect real mic speech energy to cancel silence timer immediately
        const samples = new Int16Array(event.data);
        let sumSq = 0;
        for (let i = 0; i < samples.length; i += 4) {
          const s = samples[i] / 32768;
          sumSq += s * s;
        }
        const rms = Math.sqrt(sumSq / (samples.length / 4));
        if (rms > 0.025) {
          clearSilenceTimer();
        }
        ws.send(event.data);
      }
    };
    source.connect(workletNode);
    workletNode.connect(micCtx.destination);
  };

  ws.onmessage = (event) => {
    if (event.data instanceof ArrayBuffer) {
      playPcm24k(event.data);
      return;
    }
    const msg = JSON.parse(event.data);
    if (msg.type === "status") {
      const s = msg.state;
      setStatus(s[0].toUpperCase() + s.slice(1), s);
      if (s === "speaking") {
        turnCompleteReceived = false;
        clearSilenceTimer();
      }
    } else if (msg.type === "interrupted") {
      turnCompleteReceived = false;
      stopPlayback(true);
      clearSilenceTimer();
    } else if (msg.type === "tool_busy") {
      toolBusy = Boolean(msg.busy);
      if (toolBusy) clearSilenceTimer();
    } else if (msg.type === "user_transcript") {
      silencePrompts = 0;
      turnCompleteReceived = false;
      waitRequested = Boolean(msg.wait_requested);
      if (msg.termination_requested) endingCall = true;
      clearSilenceTimer();
      appendTranscript("user", msg.text);
    } else if (msg.type === "assistant_transcript") {
      appendTranscript("assistant", msg.text);
    } else if (msg.type === "latency") {
      latencyEl.textContent = `Response: ${msg.ms} ms`;
    } else if (msg.type === "turn_complete") {
      lastBubble = { role: null, el: null, text: "" };
      turnCompleteReceived = true;
      if (activeSources.length === 0 && !endingCall) armSilenceTimer();
    } else if (msg.type === "call_ended") {
      endingCall = true;
      clearSilenceTimer();
      // Give final short farewell audio at most 1.8 s to drain, then cleanly disconnect
      const remainingMs = playCtx ? Math.max(0, Math.round((playQueueTime - playCtx.currentTime) * 1000)) : 0;
      setTimeout(endCall, Math.min(1800, remainingMs + 150));
    } else if (msg.type === "error") {
      showBanner(msg.message);
      endCall();
    } else if (msg.type === "info") {
      showBanner(msg.message);
    }
  };

  ws.onerror = () => {
    showBanner("WebSocket connection error.");
  };

  ws.onclose = () => {
    if (callActive) endCall();
  };
}

function toggleMute() {
  muted = !muted;
  muteBtn.textContent = muted ? "Unmute" : "Mute";
  if (muted) {
    clearSilenceTimer();
    if (ws && ws.readyState === WebSocket.OPEN) {
      ws.send(JSON.stringify({ type: "mute" }));
    }
    setStatus("Muted", "idle");
  } else {
    setStatus("Listening", "listening");
    if (turnCompleteReceived && activeSources.length === 0) armSilenceTimer();
  }
}

function endCall() {
  callActive = false;
  turnCompleteReceived = false;
  waitRequested = false;
  clearSilenceTimer();
  stopPlayback(false);
  if (ws) {
    try {
      if (ws.readyState === WebSocket.OPEN) ws.send(JSON.stringify({ type: "end" }));
      ws.close();
    } catch {}
    ws = null;
  }
  if (workletNode) {
    workletNode.disconnect();
    workletNode = null;
  }
  if (micCtx) {
    micCtx.close().catch(() => {});
    micCtx = null;
  }
  if (playCtx) {
    playCtx.close().catch(() => {});
    playCtx = null;
  }
  if (micStream) {
    micStream.getTracks().forEach((t) => t.stop());
    micStream = null;
  }
  muted = false;
  muteBtn.textContent = "Mute";
  startBtn.disabled = false;
  voiceSelect.disabled = false;
  muteBtn.disabled = true;
  endBtn.disabled = true;
  setStatus("Ready", "idle");
}

startBtn.addEventListener("click", startCall);
muteBtn.addEventListener("click", toggleMute);
endBtn.addEventListener("click", endCall);
loadConfig();

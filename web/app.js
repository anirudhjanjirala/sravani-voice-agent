"use strict";

const statusEl = document.getElementById("status");
const bannerEl = document.getElementById("banner");
const transcriptEl = document.getElementById("transcript");
const voiceSelect = document.getElementById("voiceSelect");
const paceSelect = document.getElementById("paceSelect");
const langBadge = document.getElementById("langBadge");
const latencyEl = document.getElementById("latency");
const startBtn = document.getElementById("startBtn");
const muteBtn = document.getElementById("muteBtn");
const endBtn = document.getElementById("endBtn");

const app = document.querySelector(".app");
const phase = value => app.dataset.phase = value;
let ticker, closeTimer, started;
let ws = null;
document.querySelector("#answer").onclick = () => startCall("outbound");
document.querySelector("#decline").onclick = () => phase("idle");
document.querySelector("#again").onclick = () => phase("ringing");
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
let activeLang = "te";
let convState = "LISTENING";
let recommendedWaitMs = 0;
let speechFrames = 0;
let quietFrames = 0;
let userSpeakingSent = false;
let reportedPlayedForTurn = false;
let lastBubble = { role: null, el: null, text: "" };

const LANG_LABELS = { te: "TE", hi: "HI", ta: "TA", en: "EN" };
const SILENCE_CHECK_PROMPTS = {
  te: "Caller has been silent after your question. Ask gently once in natural Tenglish (no repeated filler): 'Hello, vinipisthondha?'",
  hi: "Caller has been silent after your question. Ask gently once in natural Hindi (no 'ji bilkul'): 'Hello, aap sun pa rahe hain?'",
  ta: "Caller has been silent after your question. Ask gently once in natural Tamil (zero Telugu words): 'Hello, kekkudhaa?'",
  en: "Caller has been silent after your question. Ask gently once in English: 'Hello, are you still there?'",
};
const SILENCE_CLOSE_PROMPTS = {
  te: "Still silent after check-in. Close gently in Tenglish and call end_call: 'Sare, tarvaatha call cheyandi. Bye!'",
  hi: "Still silent after check-in. Close gently in Hindi and call end_call: 'Theek hai, baad mein call kijiye. Bye!'",
  ta: "Still silent after check-in. Close gently in Tamil (zero Telugu words) and call end_call: 'Seri, appuram call pannunga. Bye!'",
  en: "Still silent after check-in. Close gently in English and call end_call: 'Alright, please call back anytime. Bye!'",
};

// States during which the silence timer must NEVER fire
const SILENCE_BLOCKED_STATES = new Set([
  "CUSTOMER_SPEAKING",
  "PROCESSING",
  "TOOL_EXECUTION",
  "AGENT_SPEAKING",
  "CALL_ENDING",
]);

function setLangBadge(code) {
  if (!code || !LANG_LABELS[code]) return;
  activeLang = code;
  if (langBadge) langBadge.textContent = "Lang: " + LANG_LABELS[code];
}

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
    // 0.94 headroom avoids harsh digital clipping on occasional loud 24 kHz peaks
    float32[i] = Math.max(-1, Math.min(1, (int16[i] / 32768) * 0.94));
  }
  const buffer = playCtx.createBuffer(1, float32.length, 24000);
  buffer.copyToChannel(float32, 0);

  const src = playCtx.createBufferSource();
  const rate = Number(paceSelect?.value || 1.0);
  src.playbackRate.value = rate;
  const gain = playCtx.createGain();
  gain.gain.value = 1.0;
  src.buffer = buffer;
  src.connect(gain);
  gain.connect(playCtx.destination);

  // 40 ms jitter buffer pre-roll avoids choppy gaps without adding latency
  const now = playCtx.currentTime;
  if (playQueueTime <= now) playQueueTime = now + 0.04;
  src.start(playQueueTime);
  if (!reportedPlayedForTurn && ws && ws.readyState === WebSocket.OPEN) {
    reportedPlayedForTurn = true;
    ws.send(JSON.stringify({ type: "first_audio_played" }));
  }
  playQueueTime += buffer.duration / rate;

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
  if (
    !callActive ||
    muted ||
    toolBusy ||
    endingCall ||
    activeSources.length > 0 ||
    SILENCE_BLOCKED_STATES.has(convState)
  ) {
    return;
  }
  // Patient human phone-call timing:
  // - Explicit wait request ("okka nimisham" / "ek minute"): 30 s
  // - Caller paused / thinking / hesitation: 16 s
  // - Normal completed turn silence: 12 s first check-in, 15 s before polite close
  const isThinkingOrPaused =
    convState === "CUSTOMER_THINKING" ||
    convState === "CUSTOMER_PAUSED" ||
    recommendedWaitMs >= 1000;
  const delayMs = waitRequested
    ? 30000
    : silencePrompts === 0
      ? (isThinkingOrPaused ? 16000 : 12000)
      : 15000;

  silenceTimer = setTimeout(() => {
    if (
      !callActive ||
      muted ||
      toolBusy ||
      endingCall ||
      activeSources.length > 0 ||
      SILENCE_BLOCKED_STATES.has(convState) ||
      !ws ||
      ws.readyState !== WebSocket.OPEN
    ) {
      return;
    }
    silencePrompts += 1;
    waitRequested = false;
    if (silencePrompts === 1) {
      ws.send(JSON.stringify({
        type: "prompt",
        text: SILENCE_CHECK_PROMPTS[activeLang] || SILENCE_CHECK_PROMPTS.te,
      }));
    } else if (silencePrompts === 2) {
      endingCall = true;
      ws.send(JSON.stringify({
        type: "prompt",
        text: SILENCE_CLOSE_PROMPTS[activeLang] || SILENCE_CLOSE_PROMPTS.te,
      }));
      closeTimer = setTimeout(endCall, 7000);
    }
  }, delayMs);
}

async function loadConfig() {
  try {
    const r = await fetch("/api/config");
    const cfg = await r.json();
    document.getElementById("title").textContent = `${cfg.agent_name} · ${cfg.company}`;
    voiceSelect.replaceChildren();
    for (const v of cfg.voices || ["te-in-csagent-5"]) {
      const opt = new Option(v, v);
      if (v === cfg.default_voice) opt.selected = true;
      voiceSelect.append(opt);
    }
  } catch {
    showBanner("Could not load config from server.");
  }
}

async function startCall(direction = "inbound") {
  phase("active");
  document.querySelector("#duration").textContent = "00:00";
  showBanner("");
  transcriptEl.replaceChildren();
  lastBubble = { role: null, el: null, text: "" };
  silencePrompts = 0;
  turnCompleteReceived = false;
  waitRequested = false;
  toolBusy = false;
  endingCall = false;
  muted = false;
  convState = "LISTENING";
  recommendedWaitMs = 0;
  speechFrames = 0;
  quietFrames = 0;
  userSpeakingSent = false;
  reportedPlayedForTurn = false;
  setLangBadge("te");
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
    phase("idle");
    startBtn.disabled = false;
    voiceSelect.disabled = false;
    return;
  }

  try {
  playCtx = new AudioContext({ sampleRate: 24000 });
  playQueueTime = playCtx.currentTime;

  const proto = location.protocol === "https:" ? "wss" : "ws";
  const voice = encodeURIComponent(voiceSelect.value || "te-in-csagent-5");
  ws = new WebSocket(`${proto}://${location.host}/ws?voice=${voice}&direction=${direction}`);
  ws.binaryType = "arraybuffer";

  const socket = ws;
  ws.onopen = async () => {
    if (socket !== ws) return;
    try {
    callActive = true;
    muteBtn.disabled = false;
    endBtn.disabled = false;

    const context = micCtx = new AudioContext();
    await Promise.all([context.resume(), playCtx.resume()]);
    if (ws !== socket) return;
    await micCtx.audioWorklet.addModule("/static/mic-worklet.js");
    if (socket !== ws) return;
    const source = micCtx.createMediaStreamSource(micStream);
    workletNode = new AudioWorkletNode(micCtx, "mic-pcm16-processor");
    workletNode.port.onmessage = (event) => {
      if (!muted && ws && ws.readyState === WebSocket.OPEN) {
        // Require 3 consecutive ~32 ms frames (~96 ms) of real speech energy
        // so coughs, clicks, and ambient noise do NOT reset/corrupt silence timers.
        const samples = new Int16Array(event.data);
        let sumSq = 0;
        for (let i = 0; i < samples.length; i += 4) {
          const s = samples[i] / 32768;
          sumSq += s * s;
        }
        const rms = Math.sqrt(sumSq / (samples.length / 4));
        // Stronger noise/sneeze guard: require RMS > 0.038 for 4 frames (~128 ms),
        // or 5 frames (~160 ms) while agent is speaking so sneezes/coughs/background
        // chatter do not fire false barge-ins. Hold 8 quiet frames before ending speech.
        const threshold = activeSources.length > 0 ? 0.042 : 0.036;
        const neededFrames = activeSources.length > 0 ? 5 : 4;
        if (rms > threshold) {
          speechFrames += 1;
          quietFrames = 0;
          if (speechFrames >= neededFrames) {
            clearSilenceTimer();
            silencePrompts = 0;
            if (!userSpeakingSent) {
              userSpeakingSent = true;
              ws.send(JSON.stringify({ type: "vad", speaking: true }));
            }
          }
        } else {
          quietFrames += 1;
          if (quietFrames >= 8) {
            if (userSpeakingSent) {
              userSpeakingSent = false;
              ws.send(JSON.stringify({ type: "vad", speaking: false }));
              if (turnCompleteReceived && activeSources.length === 0) armSilenceTimer();
            }
            speechFrames = 0;
          }
        }
        ws.send(event.data);
      }
    };
    source.connect(workletNode);
    workletNode.connect(micCtx.destination);
    } catch {
      if (socket === ws) {
        showBanner("Mic start avvaledu. Try again.");
        endCall();
      }
    }
  };

  ws.onmessage = (event) => {
    if (socket !== ws) return;
    if (event.data instanceof ArrayBuffer) {
      playPcm24k(event.data);
      return;
    }
    const msg = JSON.parse(event.data);
    if (msg.type === "status") {
      const s = msg.state;
      if (s === "listening" && !ticker) {
        started = Date.now();
        ticker = setInterval(() => {
          const seconds = Math.floor((Date.now()-started)/1000);
          document.querySelector("#duration").textContent = [Math.floor(seconds/60), seconds%60].map(n=>String(n).padStart(2,"0")).join(":");
        }, 1000);
      }
      setStatus(s[0].toUpperCase() + s.slice(1), s);
      if (s === "speaking") {
        turnCompleteReceived = false;
        reportedPlayedForTurn = false;
        clearSilenceTimer();
      }
    } else if (msg.type === "conv_state") {
      convState = msg.state || convState;
      if (typeof msg.recommended_wait_ms === "number") {
        recommendedWaitMs = msg.recommended_wait_ms;
      }
      if (SILENCE_BLOCKED_STATES.has(convState)) {
        clearSilenceTimer();
      }
    } else if (msg.type === "interrupted") {
      turnCompleteReceived = false;
      convState = "INTERRUPTED";
      stopPlayback(true);
      clearSilenceTimer();
    } else if (msg.type === "tool_busy") {
      toolBusy = Boolean(msg.busy);
      if (toolBusy) clearSilenceTimer();
    } else if (msg.type === "language") {
      setLangBadge(msg.code);
    } else if (msg.type === "user_transcript") {
      silencePrompts = 0;
      turnCompleteReceived = false;
      waitRequested = Boolean(msg.wait_requested);
      if (msg.language) setLangBadge(msg.language);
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
      convState = "CALL_ENDING";
      clearSilenceTimer();
      const remainingMs = playCtx ? Math.max(0, Math.round((playQueueTime - playCtx.currentTime) * 1000)) : 0;
      clearTimeout(closeTimer);
      closeTimer = setTimeout(endCall, remainingMs + 150);
    } else if (msg.type === "error") {
      showBanner(msg.message);
      endCall();
    } else if (msg.type === "info") {
      if (!msg.message.startsWith("Checked:")) showBanner(msg.message);
    }
  };

  ws.onerror = () => {
    if (ws !== socket) return;
    showBanner("WebSocket connection error.");
  };

  ws.onclose = () => {
    if (socket === ws && !closeTimer) endCall();
  };
  } catch {
    showBanner("Audio unavailable. Try again.");
    endCall();
  }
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
  clearInterval(ticker);
  clearTimeout(closeTimer);
  ticker = closeTimer = null;
  phase("idle");
  callActive = false;
  turnCompleteReceived = false;
  waitRequested = false;
  convState = "LISTENING";
  recommendedWaitMs = 0;
  speechFrames = 0;
  quietFrames = 0;
  userSpeakingSent = false;
  reportedPlayedForTurn = false;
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

startBtn.addEventListener("click", () => startCall());
muteBtn.addEventListener("click", toggleMute);
endBtn.addEventListener("click", endCall);
loadConfig();

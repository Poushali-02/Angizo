/**
 * angizo-extension/src/webview/main.js
 *
 * Webview client script running inside the VS Code Webview iframe.
 * Handles UI events, text commands, audio recording, and relays messages
 * to/from the Extension Host via acquireVsCodeApi().
 */

(function () {
  const vscode = acquireVsCodeApi();
  const statusEl = document.getElementById('status');
  const logEl = document.getElementById('log');
  const observerStripEl = document.getElementById('observerStrip');
  const observerTextEl = document.getElementById('observerText');
  
  // UI Elements
  const micBtn = document.getElementById('micBtn');
  const textInput = document.getElementById('textInput');
  const sendBtn = document.getElementById('sendBtn');
  const confirmArea = document.getElementById('confirmArea');
  const confirmPrompt = document.getElementById('confirmPrompt');
  const yesBtn = document.getElementById('yesBtn');
  const noBtn = document.getElementById('noBtn');

  function escapeHtml(str) {
    return String(str)
      .replace(/&/g, '&amp;')
      .replace(/</g, '&lt;')
      .replace(/>/g, '&gt;')
      .replace(/"/g, '&quot;');
  }

  // --- What it noticed: one line per event, newest at the bottom ---
  const ICONS = {
    angizo: '<path d="M7 17c-2 0-3-1.5-3-3s1.5-3 3-3 3 1.5 3 3M17 17c2 0 3-1.5 3-3s-1.5-3-3-3-3 1.5-3 3M9 20c1 .7 2 1 3 1s2-.3 3-1M8 8.5L6 4l4 2.5M16 8.5L18 4l-4 2.5"/>',
    you: '<circle cx="12" cy="8" r="3.5"/><path d="M5 20c1-4 4-6 7-6s6 2 7 6"/>',
    error: '<path d="M4 6l5 5-5 5M11 17h8"/>',
    copilot: '<path d="M12 3l2.5 5.5L20 11l-5.5 2.5L12 19l-2.5-5.5L4 11l5.5-2.5z"/>',
    system: '<circle cx="12" cy="12" r="3"/>',
  };
  const WHO = { angizo: 'Angizo', you: 'You', error: 'Error', copilot: 'Code', system: '' };
  // The old feed labels, as kinds of event
  const KIND_OF_TAG = {
    'INPUT COMMAND': 'you',
    'VOICE COMMAND': 'you',
    'ANGIZO REASONING': 'angizo',
    'ERROR ANALYSIS': 'error',
    'OBSERVER NARRATION': 'copilot',
    'SYSTEM EVENT': 'system',
  };
  const MAX_EVENTS = 60;

  function addFeedItem(tag, text, type = 'system') {
    if (!logEl || !text) return;
    const kind = KIND_OF_TAG[tag] || (type === 'user' ? 'you' : type === 'assistant' ? 'angizo' : 'system');
    const time = new Date().toLocaleTimeString([], { hour: '2-digit', minute: '2-digit' });
    const who = WHO[kind];

    const item = document.createElement('li');
    item.className = 'event ' + kind;
    item.tabIndex = 0;
    item.setAttribute('aria-label', `${who ? who + ': ' : ''}${text}, at ${time}`);
    const replay = kind === 'you' || kind === 'system' ? '' :
      '<button class="replay" type="button" aria-label="Say it again" title="Say it again">' +
      '<svg width="13" height="13" viewBox="0 0 24 24" fill="currentColor" aria-hidden="true"><path d="M8 5l11 7-11 7z"/></svg></button>';
    item.innerHTML =
      `<span class="icon" aria-hidden="true"><svg width="15" height="15" viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="2.2" stroke-linecap="round" stroke-linejoin="round">${ICONS[kind]}</svg></span>` +
      `<div class="body"><div>${who ? `<span class="who">${who}:</span> ` : ''}${escapeHtml(text)}</div>` +
      `<div class="when">${time}</div></div>${replay}`;
    const btn = item.querySelector('.replay');
    if (btn) btn.addEventListener('click', () => vscode.postMessage({ type: 'say_again', text }));

    logEl.appendChild(item);
    while (logEl.children.length > MAX_EVENTS) logEl.removeChild(logEl.firstChild);
    logEl.scrollTop = logEl.scrollHeight;
  }

  function log(msg) {
    if (!msg) return;
    const str = String(msg).trim();

    if (str.startsWith('Sent text:')) {
      addFeedItem('INPUT COMMAND', str.replace(/^Sent text:\s*/, ''), 'user');
    } else if (str.startsWith('Transcribed:')) {
      addFeedItem('VOICE COMMAND', str.replace(/^Transcribed:\s*/, ''), 'user');
    } else if (str.startsWith('Backend:')) {
      const clean = str.replace(/^Backend:\s*/, '');
      if (clean.startsWith('Workspace set to') || clean.startsWith('WebSocket') || clean.startsWith('Connected') || clean.startsWith('Session')) {
        addFeedItem('SYSTEM EVENT', clean, 'system');
      } else {
        addFeedItem('ANGIZO REASONING', clean, 'assistant');
      }
    } else {
      // Mic and audio housekeeping: the cat and the "Now" line already show it
      console.log('[Angizo panel]', str);
    }
  }

  // --- What Angizo is saying, for people around who can't hear it ---
  const sayingEl = document.getElementById('saying');
  const sayingLabelEl = document.getElementById('sayingLabel');
  const sayingTextEl = document.getElementById('sayingText');
  const stopBtn = document.getElementById('stopBtn');
  if (stopBtn) {
    // Stop: the extension silences the backend's voice (or this panel's) and the rest of the reply
    stopBtn.addEventListener('click', () => vscode.postMessage({ type: 'stop_speaking' }));
  }
  // Stop was pressed: the rest of the current reply (rest_of_reply) is shown but not played,
  // until Angizo has something new to say
  let hushed = false;
  function showSaying(text, append) {
    if (!sayingEl || !sayingTextEl || !text) return;
    sayingTextEl.textContent = append && sayingTextEl.textContent ? `${sayingTextEl.textContent} ${text}` : text;
    sayingEl.hidden = false;
  }

  // --- Zero Dead-Air Processing Audio Ticker ---
  let pendingRequestTicker = null;

  function startProcessingAudio() {
    stopProcessingAudio();
    playEarcon('start');
    // No spoken filler here: the backend answers every command at once with a short
    // acknowledgement in the Sarvam voice ("Reading your changes."), see the 'ack' message.
    
    // Continuous tick chime sound every 1.8s while waiting for backend LLM response
    pendingRequestTicker = setInterval(() => {
      playEarcon('tick');
    }, 1800);
  }

  function stopProcessingAudio() {
    if (pendingRequestTicker) {
      clearInterval(pendingRequestTicker);
      pendingRequestTicker = null;
    }
  }

  // --- UI Event Listeners ---
  if (sendBtn && textInput) {
    sendBtn.addEventListener('click', () => {
      const text = textInput.value.trim();
      if (text) {
        log('Sent text: ' + text);
        startProcessingAudio();
        vscode.postMessage({ type: 'text_command', text });
        textInput.value = '';
      }
    });

    textInput.addEventListener('keypress', (e) => {
      if (e.key === 'Enter') {
        sendBtn.click();
      }
    });
  }


  if (micBtn) {
    micBtn.disabled = false;
    micBtn.addEventListener('click', () => {
      // Same as Ctrl+Alt+Space: cut off any speech, then start or stop listening
      AudioQueue.stop();
      vscode.postMessage({ type: 'toggle_backend_mic' });
    });
  }

  if (yesBtn && noBtn && confirmArea) {
    yesBtn.addEventListener('click', () => {
      addFeedItem('INPUT COMMAND', 'Confirmed action: Yes', 'user');
      vscode.postMessage({ type: 'confirm_response', confirmed: true });
      confirmArea.style.display = 'none';
    });

    noBtn.addEventListener('click', () => {
      addFeedItem('INPUT COMMAND', 'Confirmed action: Cancel', 'user');
      vscode.postMessage({ type: 'confirm_response', confirmed: false });
      confirmArea.style.display = 'none';
    });

    // Listen for Alt+Y (confirm) and Alt+N (cancel) shortcuts when focused inside the webview
    window.addEventListener('keydown', (e) => {
      const isAltY = e.altKey && (e.key === 'y' || e.key === 'Y');
      const isAltN = e.altKey && (e.key === 'n' || e.key === 'N');
      
      if (confirmArea.style.display !== 'none') {
        if (isAltY) {
          e.preventDefault();
          yesBtn.click();
        } else if (isAltN) {
          e.preventDefault();
          noBtn.click();
        }
      }
    });
  }

  // --- Audio State ---
  let isCapturing = false;

  // --- Pre-cache Female Voice (async voice load fix for Windows/Chromium) ---
  let cachedFemaleVoice = null;
  function cacheFemaleVoice() {
    const voices = window.speechSynthesis.getVoices();
    if (voices.length === 0) return;
    cachedFemaleVoice = voices.find(v =>
      /zira|female|hazel|samantha|victoria|karen|eva|catherine|anushka/i.test(v.name) &&
      !/david|mark|george|james|male|guy/i.test(v.name)
    ) || voices.find(v => !/david|mark|george|james|male/i.test(v.name) && v.lang.startsWith('en'));
    if (cachedFemaleVoice) {
      console.log('[Webview Speech] Cached female voice:', cachedFemaleVoice.name);
    }
  }
  if ('speechSynthesis' in window) {
    window.speechSynthesis.onvoiceschanged = cacheFemaleVoice;
    cacheFemaleVoice();
  }

  // --- Web Audio Earcon Synthesizer ---
  // Synthesizes 4 distinct earcon tones locally via OscillatorNode (<5ms latency).
  let audioCtxEarcon = null;
  let audioCtxPrewarmed = false;

  function getEarconContext() {
    if (!audioCtxEarcon || audioCtxEarcon.state === 'closed') {
      audioCtxEarcon = new (window.AudioContext || window.webkitAudioContext)();
    }
    if (audioCtxEarcon.state === 'suspended') {
      audioCtxEarcon.resume().catch(() => {});
    }
    return audioCtxEarcon;
  }

  // Pre-warm AudioContext on first user interaction (click/key) to guarantee earcons fire.
  // Browsers block audio until a user gesture has occurred at least once.
  function prewarmAudioContext() {
    if (audioCtxPrewarmed) return;
    try {
      const ctx = getEarconContext();
      // Play a silent node to unblock the context
      const buf = ctx.createBuffer(1, 1, 22050);
      const src = ctx.createBufferSource();
      src.buffer = buf;
      src.connect(ctx.destination);
      src.start(0);
      audioCtxPrewarmed = true;
      console.log('[Webview Audio] AudioContext pre-warmed — earcons ready');
    } catch (e) { /* silent */ }
  }
  // Attach to common user gestures
  document.addEventListener('click', prewarmAudioContext, { once: false, capture: true });
  document.addEventListener('keydown', prewarmAudioContext, { once: false, capture: true });
  // Also try immediately (may work if no autoplay block in VS Code webview)
  setTimeout(prewarmAudioContext, 500);

  function playTone(freq, duration, type = 'sine', gain = 0.18) {
    try {
      const ctx = getEarconContext();
      const osc = ctx.createOscillator();
      const gainNode = ctx.createGain();
      osc.connect(gainNode);
      gainNode.connect(ctx.destination);
      osc.frequency.setValueAtTime(freq, ctx.currentTime);
      osc.type = type;
      gainNode.gain.setValueAtTime(gain, ctx.currentTime);
      gainNode.gain.exponentialRampToValueAtTime(0.001, ctx.currentTime + duration);
      osc.start(ctx.currentTime);
      osc.stop(ctx.currentTime + duration);
    } catch (e) { /* silent fail */ }
  }

  // Who speaks, agreed by the extension with the backend (src/voice-mode.ts):
  //   'panel'    this panel speaks: clips, beeps, and the system voice when there is no clip;
  //   'backend'  the backend speaks; this panel only plays a clip the backend left for it;
  //   'unknown'  not agreed yet: the same as 'backend', so nothing is ever said twice.
  let voiceMode = 'unknown';

  function playEarcon(type) {
    if (voiceMode !== 'panel') {
      if (type === 'error') flashCatError();
      return;
    }
    switch (type) {
      case 'start':
        // Ascending two-tone chime: A4 then C5
        playTone(440, 0.12, 'sine', 0.15);
        setTimeout(() => playTone(523, 0.18, 'sine', 0.12), 100);
        break;
      case 'tick':
        // Crisp audible woodblock click pulse
        playTone(850, 0.06, 'sine', 0.35);
        setTimeout(() => playTone(1200, 0.04, 'triangle', 0.25), 25);
        break;
      case 'complete':
        // Satisfying rising chime: C5 -> E5
        playTone(523, 0.15, 'sine', 0.15);
        setTimeout(() => playTone(659, 0.25, 'sine', 0.12), 130);
        break;
      case 'error':
        // Low double-tone: 200Hz + 160Hz
        playTone(200, 0.2, 'sawtooth', 0.14);
        setTimeout(() => playTone(160, 0.2, 'sawtooth', 0.12), 220);
        flashCatError();
        break;
      case 'mic_on':
        // Rising blip: the mic is listening
        playTone(660, 0.08, 'sine', 0.2);
        setTimeout(() => playTone(880, 0.1, 'sine', 0.18), 70);
        break;
      case 'mic_off':
        // Falling blip: the mic stopped
        playTone(880, 0.08, 'sine', 0.18);
        setTimeout(() => playTone(587, 0.12, 'sine', 0.16), 70);
        break;
    }
  }

  // --- The cat: a picture of what Angizo is doing (decorative; everything is also spoken) ---
  const catEl = document.getElementById('cat');
  const catCaptionEl = document.getElementById('catCaption');
  const catHintEl = document.getElementById('catHint');
  // [what it is doing, the key that matters now]
  const CAT_CAPTIONS = {
    idle: ['Ready', 'Ctrl+Alt+Space to talk, Ctrl+Alt+H for hands-free'],
    listening: ['Listening…', 'Stop talking and I stop too'],
    thinking: ['Thinking…', ''],
    speaking: ['Talking', 'Ctrl+Alt+Space cuts me off'],
    waiting: ['Waiting for your yes', 'Alt+Y for yes, Alt+N for no'],
    error: ['Something went wrong', ''],
  };
  // Hands-free hearing: 'off', 'waiting' (for the wake phrase) or 'unavailable'
  let hearingPhrase = 'Hey Angizo';
  const hearBtn = document.getElementById('hearBtn');
  const hearLabel = document.getElementById('hearLabel');
  if (hearBtn) {
    hearBtn.addEventListener('click', () => vscode.postMessage({ type: 'toggle_hearing' }));
  }
  // Hands-free states from the backend: 'off', 'waiting' (for the phrase), 'conversation'
  // (listening for the next thing without the phrase), 'paused' (another app has the mic),
  // 'elsewhere' (another VS Code window listens), 'unavailable'.
  function setHearing(state, detail) {
    const on = state === 'waiting' || state === 'conversation' || state === 'paused';
    const text = {
      waiting: `Hands-free: on, say "${hearingPhrase}"`,
      conversation: 'Hands-free: in a conversation, just talk',
      paused: `Hands-free: paused, ${detail || 'another app is using the microphone'}`,
      elsewhere: 'Hands-free: listening in another window',
      unavailable: 'Hands-free: unavailable',
    }[state] || 'Hands-free: off';
    if (hearBtn) {
      hearBtn.setAttribute('aria-checked', on ? 'true' : 'false');
      hearBtn.classList.toggle('unavailable', state === 'unavailable');
      if (hearLabel) hearLabel.textContent = text;
      hearBtn.setAttribute('aria-label', `${text}. Control Alt H switches it.`);
    }
    CAT_CAPTIONS.idle = state === 'waiting' ? [`Listening for "${hearingPhrase}"`, 'Ctrl+Alt+H turns hearing off']
      : state === 'conversation' ? ['Listening for your next words', 'Say "thanks" to end the conversation']
      : state === 'paused' ? ['Paused', detail ? `${detail}` : 'Another app is using the microphone']
      : ['Ready', 'Ctrl+Alt+Space to talk, Ctrl+Alt+H for hands-free'];
    if (catEl) catEl.removeAttribute('data-state'); // refresh the caption now
    updateCat();
  }
  let catListening = false;
  let catTranscribing = false;
  let catErrorUntil = 0;

  function flashCatError(caption, ms) {
    catErrorUntil = Date.now() + (ms || 1600);
    CAT_CAPTIONS.error = ['Something went wrong', caption || ''];
    if (catEl) catEl.removeAttribute('data-state'); // show the new caption even if already in error
    updateCat();
  }

  // The extension tells the panel what state the cat is in (the floating cat shows the same)
  let hostCatState = 'idle';

  function catState() {
    if (Date.now() < catErrorUntil) return 'error';
    return hostCatState;
  }

  function updateCat() {
    if (!catEl) return;
    const state = catState();
    if (catEl.getAttribute('data-state') !== state) {
      catEl.setAttribute('data-state', state);
      const [title, hint] = CAT_CAPTIONS[state];
      if (catCaptionEl) catCaptionEl.textContent = title;
      if (catHintEl) catHintEl.textContent = hint;
      // "Saying" while it talks, "Last said" after
      if (sayingLabelEl) sayingLabelEl.textContent = state === 'speaking' ? 'Saying' : 'Last said';
      if (stopBtn) stopBtn.hidden = state !== 'speaking';
    }
  }
  setInterval(updateCat, 250);

  // --- Observer Status Strip ---
  function updateObserverStrip(state, extra) {
    if (!observerStripEl || !observerTextEl) return;
    switch (state) {
      case 'generating':
        observerStripEl.style.display = 'flex';
        observerTextEl.textContent = `Code coming into ${extra || 'a file'}…`;
        observerStripEl.className = 'observer-strip generating';
        break;
      case 'complete':
        observerStripEl.style.display = 'flex';
        observerTextEl.textContent = `Done: ${extra || 0} lines added`;
        observerStripEl.className = 'observer-strip complete';
        setTimeout(() => {
          if (observerStripEl) observerStripEl.style.display = 'none';
        }, 4000);
        break;
      case 'file_created':
        observerStripEl.style.display = 'flex';
        observerTextEl.textContent = `New file: ${extra || ''}`;
        observerStripEl.className = 'observer-strip file';
        setTimeout(() => {
          if (observerStripEl) observerStripEl.style.display = 'none';
        }, 4000);
        break;
      case 'idle':
      default:
        observerStripEl.style.display = 'none';
        break;
    }
  }

  // Browser Web Speech API — ONLY used as last-resort fallback when cloud TTS fails.
  function speakText(text) {
    if (!text || typeof text !== 'string') return;
    if (voiceMode !== 'panel') return; // the one place the system voice is used: only as the voice
    try {
      if ('speechSynthesis' in window) {
        window.speechSynthesis.cancel();
        const cleanText = text.replace(/[*_#`~]/g, '').trim();
        const utterance = new SpeechSynthesisUtterance(cleanText);
        utterance.rate = 1.05;
        utterance.pitch = 1.15;
        if (cachedFemaleVoice) utterance.voice = cachedFemaleVoice;
        window.speechSynthesis.speak(utterance);
        console.log('[Webview Speech] Web Speech API fallback (Female):', cleanText.substring(0, 60));
      }
    } catch (err) {
      console.warn('[Webview Speech] SpeechSynthesis error:', err);
    }
  }

  // ═══════════════════════════════════════════════════════════════════════════
  // AudioQueueManager — Sequential, gap-free audio playback
  // Queues earcon sounds and cloud TTS narration so they play one after another
  // without overlap or stutter. Higher priority items can interrupt lower ones.
  // ═══════════════════════════════════════════════════════════════════════════
  // ═══════════════════════════════════════════════════════════════════════════
  // SpeechStreams — a reply streamed from Speko, as raw 16-bit PCM chunks.
  // Each chunk becomes an AudioBuffer scheduled right after the previous one, so the reply
  // starts playing when its first chunk arrives instead of when the whole clip is ready.
  // ═══════════════════════════════════════════════════════════════════════════
  const SpeechStreams = {
    _streams: {},      // id -> { chunks: [{pcm, rate}], done, failed, fallbackB64, player }
    _cancelled: new Set(),

    get(id) {
      if (!this._streams[id]) {
        this._streams[id] = { chunks: [], done: false, failed: false, fallbackB64: '', player: null };
      }
      return this._streams[id];
    },

    /** An audio_chunk message from the backend. */
    receive(msg) {
      if (!msg.stream || this._cancelled.has(msg.stream)) return;
      const st = this.get(msg.stream);
      if (msg.pcm_base64) st.chunks.push({ pcm: msg.pcm_base64, rate: msg.sample_rate || 24000 });
      if (msg.done) {
        st.done = true;
        st.failed = !!msg.failed;
        st.fallbackB64 = msg.audio_base64 || '';
      }
      if (st.player) st.player.pump();
    },

    /** Play stream `id`; calls onEnd once, when it has finished or was stopped. */
    play(id, fallbackText, onEnd) {
      const st = this.get(id);
      const ctx = getEarconContext();
      let nextAt = 0;
      let playing = 0;      // buffers scheduled and not yet ended
      let played = 0;       // chunks taken from st.chunks
      let ended = false;
      const sources = [];

      const finish = () => {
        if (ended) return;
        ended = true;
        delete this._streams[id];
        onEnd();
      };

      const player = {
        pump: () => {
          if (ended) return;
          while (played < st.chunks.length) {
            const { pcm, rate } = st.chunks[played++];
            const bytes = Uint8Array.from(atob(pcm), (c) => c.charCodeAt(0));
            const samples = new Int16Array(bytes.buffer, 0, bytes.length >> 1);
            if (!samples.length) continue;
            const buffer = ctx.createBuffer(1, samples.length, rate);
            const data = buffer.getChannelData(0);
            for (let i = 0; i < samples.length; i++) data[i] = samples[i] / 32768;
            const src = ctx.createBufferSource();
            src.buffer = buffer;
            src.connect(ctx.destination);
            // A small lead on the first chunk avoids a click; later ones join seamlessly
            nextAt = Math.max(nextAt, ctx.currentTime + 0.05);
            src.start(nextAt);
            nextAt += buffer.duration;
            playing++;
            sources.push(src);
            src.onended = () => {
              playing--;
              player.pump();
            };
          }
          if (!st.done || playing > 0) return;
          if (played === 0 && st.fallbackB64) {
            // The stream failed before any audio: play the one-shot clip in its place
            ended = true;
            delete this._streams[id];
            AudioQueue._queue.unshift({ base64Data: st.fallbackB64, fallbackText, priority: 0 });
            onEnd();
            return;
          }
          if (played === 0 && st.failed && fallbackText) speakText(fallbackText);
          finish();
        },
        stop: () => {
          for (const src of sources) { try { src.onended = null; src.stop(); } catch (e) {} }
          ended = true;
        },
      };
      st.player = player;
      player.pump();
    },

    /** Stop everything: the playing stream, and any still arriving (their late chunks are dropped). */
    cancelAll() {
      for (const id of Object.keys(this._streams)) {
        const st = this._streams[id];
        if (st.player) st.player.stop();
        this._cancelled.add(id);
      }
      this._streams = {};
    },
  };

  const AudioQueue = {
    _queue: [],          // Array of { base64, fallbackText, priority }
    _player: null,       // Shared HTMLAudioElement
    _playing: false,

    /** Add audio to the queue and start playback if idle. */
    enqueue(base64Data, fallbackText = '', priority = 0, streamId = '') {
      // If a higher-priority item arrives (e.g. runtime error > syntax error),
      // stop current audio and jump to new content.
      if (priority > 1 && this._playing) {
        this.stop();
      }
      if (streamId) SpeechStreams.get(streamId); // start collecting its chunks now
      this._queue.push({ base64Data, fallbackText, priority, streamId });
      if (!this._playing) this._playNext();
    },

    /** Stop current playback and flush the queue. */
    stop() {
      if (this._player) {
        try { this._player.pause(); this._player.currentTime = 0; } catch(e) {}
      }
      if ('speechSynthesis' in window) window.speechSynthesis.cancel();
      this._queue = [];
      this._playing = false;
      SpeechStreams.cancelAll();
    },

    /** Internal: play the next item in the queue. */
    _playNext() {
      if (this._queue.length === 0) {
        if (this._playing) {
          // Finished talking (not cut off: stop() clears _playing first). Hands-free uses
          // this to listen for a follow-up without the wake phrase.
          vscode.postMessage({ type: 'speech_done' });
        }
        this._playing = false;
        return;
      }
      if (!this._playing) vscode.postMessage({ type: 'speech_start' });
      this._playing = true;
      const { base64Data, fallbackText, streamId } = this._queue.shift();

      if (streamId && !(base64Data && base64Data.length > 50)) {
        // Audio that is still arriving from Speko: play the chunks as they come
        SpeechStreams.play(streamId, fallbackText, () => this._playNext());
        return;
      }

      if (base64Data && base64Data.length > 50) {
        try {
          const mimeType = base64Data.startsWith('UklGR') ? 'audio/wav' : 'audio/mp3';
          if (!this._player) this._player = new Audio();
          this._player.src = `data:${mimeType};base64,${base64Data}`;
          this._player.onended = () => this._playNext();
          this._player.onerror = () => {
            console.warn('[AudioQueue] Audio element error, trying Web Speech fallback');
            if (fallbackText) speakText(fallbackText);
            this._playNext();
          };
          this._player.play()
            .then(() => console.log('[AudioQueue] Playing cloud TTS audio'))
            .catch(err => {
              console.warn('[AudioQueue] play() rejected:', err);
              if (fallbackText) speakText(fallbackText);
              this._playNext();
            });
          return;
        } catch (err) {
          console.warn('[AudioQueue] Exception creating audio element:', err);
        }
      }

      // Fallback: Web Speech API
      if (fallbackText) {
        speakText(fallbackText);
        // Web Speech doesn't give us an onended event reliably; wait estimated duration
        const estimatedMs = Math.max(1500, fallbackText.length * 60);
        setTimeout(() => this._playNext(), estimatedMs);
      } else {
        this._playNext();
      }
    },
  };

  /** Legacy helper — enqueue audio narration from cloud TTS or fall back to Web Speech. */
  function playAudioNarration(base64Data, fallbackText = '', priority = 0, streamId = '') {
    // Not the voice: nothing to say, unless the backend left a clip it can't play itself
    if (voiceMode !== 'panel' && !(base64Data && base64Data.length > 50)) return;
    AudioQueue.enqueue(base64Data, fallbackText, priority, streamId);
  }

  // --- Listen for messages from the Extension Host ---
  window.addEventListener('message', async (event) => {
    const msg = event.data;

    if (msg.type === 'play_earcon') {
      playEarcon(msg.earconType);
    } else if (msg.type === 'stop_speech') {
      // Stop, the mic shortcut or a new command interrupts whatever Angizo is saying
      hushed = true;
      AudioQueue.stop();
    } else if (msg.type === 'backend_down') {
      // Mic pressed while the backend is stopped: it records the mic, so nothing can happen.
      // With the backend gone, this panel is the only one left to say so.
      voiceMode = 'panel';
      playEarcon('error');
      flashCatError('The backend is not running. Start it, then press Ctrl+Alt+Space again.', 6000);
      speakText("Angizo's backend is not running.");
    } else if (msg.type === 'floating_cat') {
      document.body.classList.toggle('floating-cat', !!msg.on);
    } else if (msg.type === 'hearing_toggled') {
      setHearing(msg.on ? 'waiting' : 'off');
    } else if (msg.type === 'speak_text') {
      speakText(msg.text);
    } else if (msg.type === 'command_sent') {
      // A command sent from the Command Palette (Angizo: Run a Command…) or a script
      log('Sent text: ' + msg.text);
      startProcessingAudio();
    } else if (msg.type === 'observer_status') {
      const extra = msg.state === 'complete' ? msg.linesAdded : msg.file;
      updateObserverStrip(msg.state, extra);
    } else if (msg.type === 'mic_toggled') {
      // Shortcut pressed: show it at once, before the backend confirms
      catListening = !!msg.listening;
    } else if (msg.type === 'voice_mode') {
      const was = voiceMode;
      voiceMode = msg.mode || 'unknown';
      if (was === 'panel' && voiceMode !== 'panel') AudioQueue.stop(); // the backend takes over
    } else if (msg.type === 'cat_state') {
      // What Angizo is doing, worked out by the extension (src/cat-mood.ts)
      hostCatState = msg.state || 'idle';
      updateCat();
    } else if (msg.type === 'backend_message') {
      const payload = msg.payload;
      if (payload.type !== 'audio_chunk' && !payload.rest_of_reply &&
          (payload.audio_base64 || payload.audio_stream || payload.type === 'ack' ||
           (payload.type === 'mic_status' && payload.state === 'recording'))) {
        hushed = false; // something new to say
      }
      if (payload.type === 'mic_status') {
        if (payload.state === 'recording') {
          isCapturing = true;
          catListening = true;
          catTranscribing = false;
          playEarcon('mic_on');
          if (micBtn) {
            micBtn.classList.add('recording');
            micBtn.setAttribute('aria-pressed', 'true');
          }
          if (statusEl) {
            statusEl.textContent = 'Listening…';
            statusEl.classList.add('listening');
          }
          log('Microphone listening (OS Recording)...');
        } else if (payload.state === 'transcribing') {
          if (catListening) playEarcon('mic_off');
          catListening = false;
          catTranscribing = true;
          if (statusEl) {
            statusEl.textContent = 'Transcribing…';
          }
          log('Transcribing voice audio...');
        } else if (payload.state === 'idle') {
          if (catListening) playEarcon('mic_off');
          isCapturing = false;
          catListening = false;
          catTranscribing = false;
          if (micBtn) {
            micBtn.classList.remove('recording');
            micBtn.setAttribute('aria-pressed', 'false');
          }
          if (statusEl) {
            statusEl.textContent = 'microphone off';
            statusEl.classList.remove('listening');
          }
          if (payload.transcript) {
            log('Transcribed: ' + payload.transcript);
          }
        }
      } else if (payload.type === 'action_result') {
        stopProcessingAudio();
        if (confirmArea) confirmArea.style.display = 'none';
        if (payload.status === 'failure' || payload.status === 'error') flashCatError();
        log('Backend: ' + payload.detail);
        showSaying(payload.spoken_text || payload.detail);
        // audio_base64 holds the first sentence; the rest follows as 'agent_continuation'
        playAudioNarration(payload.audio_base64, payload.spoken_text || payload.detail, 0, payload.audio_stream);
      } else if (payload.type === 'confirmation_request') {
        stopProcessingAudio();
        if (payload.prompt) {
          addFeedItem('ANGIZO REASONING', payload.prompt, 'assistant');
        }
        if (confirmPrompt && confirmArea) {
          confirmPrompt.textContent = payload.prompt;
          confirmArea.style.display = 'block';
        }
        // The question is in its own card: "Last said" keeps the line before it
        playAudioNarration(payload.audio_base64, payload.spoken_text || payload.prompt, 0, payload.audio_stream);
      } else if (payload.type === 'ack') {
        // Instant acknowledgement of a command, then keep ticking until the answer arrives
        if (confirmArea) confirmArea.style.display = 'none';
        showSaying(payload.text);
        playAudioNarration(payload.audio_base64, payload.text);
        if (!pendingRequestTicker) {
          pendingRequestTicker = setInterval(() => playEarcon('tick'), 1800);
        }
      } else if (payload.type === 'audio_narration' && payload.channel === 'agent_continuation') {
        // The rest of a reply whose text is already in the feed: just play it (unless it was stopped)
        showSaying(payload.narration, true);
        if (payload.rest_of_reply && hushed) {
          if (payload.audio_stream) SpeechStreams._cancelled.add(payload.audio_stream);
        } else {
          playAudioNarration(payload.audio_base64, payload.narration, 0, payload.audio_stream);
        }
      } else if (payload.type === 'barge_in') {
        // The wake phrase was heard: stop talking and listen
        AudioQueue.stop();
      } else if (payload.type === 'hearing_status') {
        if (payload.phrase) hearingPhrase = payload.phrase;
        setHearing(payload.state, payload.detail);
      } else if (payload.type === 'audio_chunk') {
        // A piece of a reply streamed from Speko (see SpeechStreams)
        SpeechStreams.receive(payload);
      } else if (payload.type === 'audio_narration') {
        stopProcessingAudio();
        const channelLabel = payload.channel === 'manual_observer' ? 'ERROR ANALYSIS'
          : payload.channel === 'greeting' ? 'ANGIZO REASONING' : 'OBSERVER NARRATION';
        if (payload.narration) {
          addFeedItem(channelLabel, payload.narration, 'assistant');
          showSaying(payload.narration);
        }
        // Play cloud TTS audio (female Sarvam/ElevenLabs) — DO NOT also call speakText
        playAudioNarration(payload.audio_base64, payload.narration);

      } else if (payload.type === 'workspace_ack') {
        if (payload.detail) {
          addFeedItem('SYSTEM EVENT', payload.detail, 'system');
        }
      } else if (payload.type === 'speech_status') {
        // The backend is talking or stopped: the extension already sets the cat's state
      } else if (payload.type !== 'workspace_ack') {
        console.log('[Angizo panel] unhandled message', payload.type);
      }
    }
  });

  // --- AudioWorklet PCM Capture ---
  async function startMicCapture() {
    if (isCapturing) {
      log('Already capturing audio');
      return;
    }

    try {
      mediaStream = await navigator.mediaDevices.getUserMedia({
        audio: {
          sampleRate: 16000,
          channelCount: 1,
          echoCancellation: true,
          noiseSuppression: true,
        }
      });

      audioContext = new AudioContext({ sampleRate: 16000 });
      
      // processorUri is injected by extension host via data attribute or global
      const processorUrl = window.processorUri || 'pcm-processor.js';
      await audioContext.audioWorklet.addModule(processorUrl);

      const source = audioContext.createMediaStreamSource(mediaStream);
      workletNode = new AudioWorkletNode(audioContext, 'pcm-processor');

      workletNode.port.onmessage = (e) => {
        const { base64 } = e.data;
        vscode.postMessage({
          type: 'audio_frame',
          data: base64
        });
      };

      source.connect(workletNode);

      isCapturing = true;
      if (micBtn) {
        micBtn.classList.add('recording');
        micBtn.setAttribute('aria-pressed', 'true');
      }
      if (statusEl) {
        statusEl.textContent = 'Listening…';
        statusEl.classList.add('listening');
      }
      log('Mic capture started (16kHz PCM)');
    } catch (err) {
      log('Mic capture error: ' + err.message);
      isCapturing = false;
      if (micBtn) {
        micBtn.classList.remove('recording');
        micBtn.setAttribute('aria-pressed', 'false');
        micBtn.title = 'Microphone error: ' + err.message;
      }
      if (statusEl) {
        statusEl.textContent = 'Mic Error';
        statusEl.classList.remove('listening');
      }
    }
  }

  function stopMicCapture() {
    if (workletNode) {
      workletNode.disconnect();
      workletNode = null;
    }
    if (mediaStream) {
      mediaStream.getTracks().forEach(t => t.stop());
      mediaStream = null;
    }
    if (audioContext) {
      audioContext.close();
      audioContext = null;
    }
    isCapturing = false;
    if (micBtn) {
      micBtn.classList.remove('recording');
      micBtn.setAttribute('aria-pressed', 'false');
    }
    if (statusEl) {
      statusEl.textContent = 'microphone off';
      statusEl.classList.remove('listening');
    }
    log('Mic capture stopped');
  }

  // Tell the extension the script is listening, so it can send anything it queued.
  updateCat();
  vscode.postMessage({ type: 'webview_ready' });
})();

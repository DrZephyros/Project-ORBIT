/* Microphone capture (16 kHz mono PCM16) and the dictation overlay UI. */
(function () {
  const bridge = window.orbitVoice;
  const card = document.getElementById('card');
  const label = document.getElementById('label');
  const wave = window.OrbitEclipse.createEclipse(document.getElementById('wave'));
  let capture = null; // { id, stream, context, node }
  let wanted = 0; // id of the recording that should be running

  function release() {
    if (!capture) return;
    const { stream, context, node } = capture;
    capture = null;
    node.onaudioprocess = null;
    node.disconnect();
    stream.getTracks().forEach((t) => t.stop());
    void context.close();
  }

  async function start(id) {
    wanted = id;
    release();
    let stream = null;
    try {
      stream = await navigator.mediaDevices.getUserMedia({
        audio: { channelCount: 1, echoCancellation: true, noiseSuppression: true, autoGainControl: true },
      });
      // Released while the microphone was still opening.
      if (wanted !== id) return stream.getTracks().forEach((t) => t.stop());
      const context = new AudioContext({ sampleRate: 16000 });
      await context.resume();
      if (wanted !== id) {
        stream.getTracks().forEach((t) => t.stop());
        return void context.close();
      }
      const source = context.createMediaStreamSource(stream);
      const node = context.createScriptProcessor(1024, 1, 1);
      node.onaudioprocess = (event) => {
        const input = event.inputBuffer.getChannelData(0);
        const pcm = new Int16Array(input.length);
        let sum = 0;
        for (let i = 0; i < input.length; i++) {
          const s = Math.max(-1, Math.min(1, input[i]));
          pcm[i] = s * 32767;
          sum += s * s;
        }
        wave.level(Math.sqrt(Math.sqrt(sum / input.length)) * 1.8);
        bridge.audio(id, pcm.buffer);
      };
      source.connect(node);
      node.connect(context.destination); // Output stays silent; this drives the node.
      capture = { id, stream, context, node };
      if (label.textContent === 'Starting microphone…') label.textContent = 'Listening — release to type';
    } catch (error) {
      if (stream) stream.getTracks().forEach((t) => t.stop());
      const reason = error && error.name === 'NotAllowedError'
        ? 'blocked. Allow it in Windows Settings → Privacy → Microphone'
        : String((error && error.message) || error);
      label.textContent = 'Microphone ' + reason;
      bridge.error(id, reason);
    }
  }

  bridge.on('start', start);
  bridge.on('stop', (id) => {
    if (wanted === id) wanted = 0;
    if (capture && capture.id === id) release();
    bridge.stopped(id);
  });
  bridge.on('level', (value) => wave.level(value));
  bridge.on('state', ({ state, message }) => {
    const moving = state === 'listening' || state === 'transcribing' || state === 'loading';
    const landed = state === 'typed' || state === 'copied';
    card.className = moving || landed ? '' : 'text';
    wave.mode(state === 'listening' ? 'listening' : landed ? 'done' : state === 'error' ? 'error' : 'thinking');
    if (state === 'listening') label.textContent = message || 'Listening — release to type';
    else if (state === 'transcribing') label.textContent = 'Transcribing…';
    else if (state === 'loading') label.textContent = message;
    else if (state === 'typed') label.textContent = '✓ ' + message;
    else if (state === 'copied') label.textContent = '📋 Copied: ' + message;
    else if (state === 'error') label.textContent = message;
    // A landed transcript keeps drawing so the diamond-ring flash can finish.
    if (moving || landed) wave.start();
    else wave.stop();
  });
})();

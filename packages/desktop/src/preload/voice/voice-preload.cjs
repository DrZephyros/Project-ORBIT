const { contextBridge, ipcRenderer } = require('electron');

contextBridge.exposeInMainWorld('orbitVoice', {
  on(name, handler) {
    if (['start', 'stop', 'level', 'state'].includes(name)) {
      ipcRenderer.on(`orbit:voice-${name}`, (_event, value) => handler(value));
    }
  },
  audio: (id, buffer) => ipcRenderer.send('orbit:voice-audio', id, buffer),
  stopped: (id) => ipcRenderer.send('orbit:voice-stopped', id),
  error: (id, reason) => ipcRenderer.send('orbit:voice-error', id, reason),
});

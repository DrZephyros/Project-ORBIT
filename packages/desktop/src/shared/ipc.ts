import type {
  ApprovalRequest,
  DeviceInfo,
  HandPointer,
  InteractionMode,
  PairingOffer,
  SessionInfo,
  SourceCatalog,
  TaskState,
  TranscriptEvent,
  WorkspaceState,
  WindowSource,
} from '@orbit/shared';

export interface OrbitStatus {
  link: 'connecting' | 'online' | 'offline';
  desktop: DeviceInfo;
  session: SessionInfo | null;
  pairing: PairingOffer | null;
  receivers: SessionInfo['receivers'];
  lastError: { code: string; message: string; at: number } | null;
  sources: WindowSource[];
}

export interface OrbitPrefs {
  allowList: { apps: string[]; sites: string[]; folders: string[] };
  broadcastSourceId: string | null;
  voiceProvider: 'groq' | 'local' | 'none';
  retainTranscripts: boolean;
  onboardingComplete: boolean;
  /**
   * Run the camera and the landmark tracker. Off means the Python service is not
   * started at all: no camera, no skeleton. Gestures are a separate switch, so
   * "track but do not act" is expressible.
   */
  gestureTrackingEnabled: boolean;
  /** Arm gesture control when tracking starts (the Enable gestures box). */
  gestureArmedByDefault: boolean;
  /** Drive the real Windows pointer with the hand, not just an in-app cursor. */
  systemPointer: boolean;
}

export interface DesktopChannel {
  /** Desktop -> main. */
  requestSources: (options: { thumbnails?: boolean; fresh?: boolean }) => Promise<WindowSource[]>;
  /** Ask the main process to authorise capture of this source id for the next getDisplayMedia call. */
  grantCapture: (sourceId: string) => Promise<{ ok: boolean; reason?: string }>;
  /**
   * Tell the main process which real window a panel on the iPad is showing, so
   * the iPad's pointer and keyboard can reach it. `null` forgets the mapping.
   */
  registerCastPanel: (panelId: string, hwnd: string | null) => Promise<{ ok: boolean }>;
  startSession: (catalog: SourceCatalog) => Promise<void>;
  stopSession: () => Promise<void>;
  setActiveSource: (sourceId: string | null) => Promise<void>;
  pushWorkspace: (state: WorkspaceState) => Promise<void>;
  offer: (panelId: string, sdp: string, deviceId?: string) => Promise<void>;
  ice: (panelId: string, candidate: { candidate: string; sdpMid: string | null; sdpMLineIndex: number | null }, deviceId?: string) => Promise<void>;
  streamStop: (panelId: string, deviceId?: string) => Promise<void>;
  /**
   * Relay the hand pointer to the receiver(s). `phase` distinguishes a move
   * from a pinch press/hold release; the receiver draws the local cursor and
   * turns down/up into real DOM pointer events.
   */
  pushPointer: (
    pointer: HandPointer,
    phase?: 'move' | 'click' | 'down' | 'up',
  ) => Promise<void>;
  revoke: (receiverId: string) => Promise<void>;
  /**
   * Rotate the pairing code and hand back the new one.
   *
   * A code lives for five minutes. When it ran out the Setup page simply showed
   * 0:00 forever: the server only ever pushed codes on its own initiative, so the
   * only way to pair after that was restarting ORBIT. This asks for a new one.
   */
  newPairingCode: () => Promise<{ ok: boolean; message: string }>;
  pushTask: (task: TaskState | null) => Promise<void>;
  pushApproval: (approval: ApprovalRequest | null) => Promise<void>;
  pushTranscript: (event: TranscriptEvent | null) => Promise<void>;
  pushVoiceState: (state: 'idle' | 'listening' | 'transcribing') => Promise<void>;
  getStatus: () => Promise<OrbitStatus>;
  getPrefs: () => Promise<OrbitPrefs>;
  setPrefs: (patch: Partial<OrbitPrefs>) => Promise<OrbitPrefs>;
  /** Opens the receiver URL in the default browser for a local test. */
  openReceiverPage: (url?: string) => Promise<void>;
  /** Opens the folder holding the persistent main-process log. */
  openLogFolder: () => Promise<{ ok: boolean; path: string; file: string | null; error: string | null }>;
  /** Renders a QR code for the pairing URL locally; returns a data URL. */
  renderQr: (payload: string) => Promise<string>;

  // --- gestures -----------------------------------------------------------
  gestureStart: () => Promise<{ ok: boolean; message: string }>;
  /** Force a fresh camera/service process, e.g. after another app held the webcam. */
  gestureRestart: () => Promise<{ ok: boolean; message: string }>;
  gestureStop: () => Promise<void>;
  gestureArm: () => Promise<{ ok: boolean; message: string }>;
  gestureDisarm: () => Promise<{ ok: boolean; message: string }>;
  /** Adopt the palm pose being held now as "aiming at the middle of the screen". */
  gestureCalibrate: () => Promise<{ ok: boolean; message: string }>;
  /** Record the current head angle as looking at the laptop or the iPad. */
  gestureGazeCalibrate: (target: 'laptop' | 'tablet') => Promise<{ ok: boolean; message: string }>;
  gestureState: () => Promise<{
    state: 'stopped' | 'starting' | 'running' | 'failed';
    error: string | null;
  }>;
}

/** Main -> renderer events. */
export interface DesktopEvents {
  status: (status: OrbitStatus) => void;
  sources: (catalog: SourceCatalog) => void;
  /**
   * The window list the main process re-read on its own.
   *
   * Enumerating windows blocks the thread the pointer runs on, so a refresh the
   * user did not ask for is deferred until the hand is out of the camera and
   * announced here instead of being awaited by the page that triggered it.
   */
  sourceList: (sources: WindowSource[]) => void;
  workspace: (state: WorkspaceState) => void;
  panelSelect: (panelId: string) => void;
  panelClose: (panelId: string) => void;
  panelReturn: (panelId: string) => void;
  panelMove: (panelId: string, rect: { x: number; y: number; width: number; height: number }) => void;
  modeSet: (mode: InteractionMode) => void;
  command: (text: string, mode: 'command' | 'dictation') => void;
  stop: () => void;
  approvalResponse: (approvalId: string, accept: boolean) => void;
  pairing: (pairing: PairingOffer) => void;
  grabTarget: (target: { hwnd: string; sourceId: string | null; title: string }) => void;
  cyclePanel: (direction: 'left' | 'right') => void;
  /** The receiver answered our offer. */
  answer: (panelId: string, sdp: string) => void;
  iceRemote: (panelId: string, candidate: { candidate: string; sdpMid: string | null; sdpMLineIndex: number | null }) => void;
  error: (code: string, message: string) => void;
}

export const IPC = {
  getStatus: 'orbit:get-status',
  getPrefs: 'orbit:get-prefs',
  setPrefs: 'orbit:set-prefs',
  requestSources: 'orbit:request-sources',
  grantCapture: 'orbit:grant-capture',
  registerCastPanel: 'orbit:register-cast-panel',
  startSession: 'orbit:start-session',
  stopSession: 'orbit:stop-session',
  setActiveSource: 'orbit:set-active-source',
  pushWorkspace: 'orbit:push-workspace',
  offer: 'orbit:offer',
  ice: 'orbit:ice',
  streamStop: 'orbit:stream-stop',
  pushPointer: 'orbit:push-pointer',
  revoke: 'orbit:revoke',
  newPairingCode: 'orbit:new-pairing-code',
  pushTask: 'orbit:push-task',
  pushApproval: 'orbit:push-approval',
  pushTranscript: 'orbit:push-transcript',
  pushVoiceState: 'orbit:push-voice-state',
  openReceiverPage: 'orbit:open-receiver-page',
  openLogFolder: 'orbit:open-log-folder',
  renderQr: 'orbit:render-qr',
  gestureStart: 'orbit:gesture-start',
  gestureRestart: 'orbit:gesture-restart',
  gestureStop: 'orbit:gesture-stop',
  gestureArm: 'orbit:gesture-arm',
  gestureDisarm: 'orbit:gesture-disarm',
  gestureCalibrate: 'orbit:gesture-calibrate',
  gestureGazeCalibrate: 'orbit:gesture-gaze-calibrate',
  gestureState: 'orbit:gesture-state',
} as const;

export const EV = {
  status: 'orbit:ev-status',
  sources: 'orbit:ev-sources',
  sourceList: 'orbit:ev-source-list',
  workspace: 'orbit:ev-workspace',
  panelSelect: 'orbit:ev-panel-select',
  panelClose: 'orbit:ev-panel-close',
  panelReturn: 'orbit:ev-panel-return',
  panelMove: 'orbit:ev-panel-move',
  modeSet: 'orbit:ev-mode-set',
  command: 'orbit:ev-command',
  stop: 'orbit:ev-stop',
  approvalResponse: 'orbit:ev-approval-response',
  pairing: 'orbit:ev-pairing',
  answer: 'orbit:ev-answer',
  iceRemote: 'orbit:ev-ice-remote',
  error: 'orbit:ev-error',
  gestureStatus: 'orbit:ev-gesture-status',
  gestureEvent: 'orbit:ev-gesture-event',
  /**
   * Which capture source the fist is actually holding, resolved by window handle.
   * `sourceId` is null when the grabbed window has no capturable surface.
   */
  grabTarget: 'orbit:ev-grab-target',
  /**
   * Move to the next or previous window on the iPad.
   *
   * A left-hand fist swipe is one gesture with two meanings, chosen by where the
   * user is looking: over the iPad it pages through the windows sent there, and
   * over the laptop it slides virtual desktops.
   */
  cyclePanel: 'orbit:ev-cycle-panel',
  gestureState: 'orbit:ev-gesture-state',
} as const;

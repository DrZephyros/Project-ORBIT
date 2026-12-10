/**
 * The app's one loading indicator.
 *
 * Three counter-rotating arcs around a breathing core: enough motion to read as
 * "working" at a glance without a blocky spinner. Sized by the parent through
 * `--boot-size`, so the same component fits a button, a preview card or the
 * small floating status pill.
 */
export function BootOrbit({ label }: { label?: string }) {
  return (
    <span className="boot-orbit" role="status" aria-label={label ?? 'Loading'}>
      <span className="boot-orbit-ring boot-orbit-a" />
      <span className="boot-orbit-ring boot-orbit-b" />
      <span className="boot-orbit-ring boot-orbit-c" />
      <span className="boot-orbit-core" />
    </span>
  );
}

/** The camera boot card, shared by the preview and the app-wide status pill. */
export function CameraBoot({ compact = false }: { compact?: boolean }) {
  return (
    <div className={`camera-boot${compact ? ' is-compact' : ''}`}>
      <BootOrbit label="Starting the camera" />
      <div className="camera-boot-copy">
        <strong>Starting the camera</strong>
        <span>
          {compact
            ? 'Waking the lens and loading the tracker…'
            : 'Releasing the webcam, loading the hand tracker and negotiating the stream. This can take a few seconds after another app has used the camera.'}
        </span>
      </div>
    </div>
  );
}

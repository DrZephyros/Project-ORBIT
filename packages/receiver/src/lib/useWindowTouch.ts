/**
 * Fingers on a shared window operate the real window on the laptop:
 * tap to click, slide to drag, hold to right-click, two fingers to scroll.
 */
import { useEffect, useMemo, useRef } from 'react';
import type { ControlAction } from '@orbit/shared';
import { WindowTouch, type RemoteTouch } from './window-touch.js';
import { videoPoint } from './trackpad.js';

export type { RemoteTouch, ControlAction };

export function useWindowTouch(panelId: string, remote?: (msg: RemoteTouch) => void) {
  const remoteRef = useRef(remote);
  remoteRef.current = remote;
  const handler = useMemo(() => new WindowTouch(panelId, (msg) => remoteRef.current?.(msg)), [panelId]);
  useEffect(() => () => handler.cancel(), [handler]);
  return useMemo(() => {
    const point = (e: React.PointerEvent<HTMLElement>) => {
      const video = e.currentTarget.querySelector('video');
      return videoPoint(
        e.clientX,
        e.clientY,
        (video ?? e.currentTarget).getBoundingClientRect(),
        video?.videoWidth ?? 0,
        video?.videoHeight ?? 0,
      );
    };
    const onChrome = (e: React.PointerEvent<HTMLElement>): boolean =>
      Boolean((e.target as Element).closest('button'));
    return {
      down: (e: React.PointerEvent<HTMLElement>) => {
        if (onChrome(e)) return;
        e.preventDefault();
        e.currentTarget.setPointerCapture(e.pointerId);
        handler.down(e.pointerId, e.clientX, e.clientY, point(e));
      },
      move: (e: React.PointerEvent<HTMLElement>) => handler.move(e.pointerId, e.clientX, e.clientY, point(e)),
      up: (e: React.PointerEvent<HTMLElement>) => handler.up(e.pointerId, point(e)),
      cancel: () => handler.cancel(),
    };
  }, [handler]);
}

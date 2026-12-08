import { useEffect, type RefObject } from "react";

import { SEEK_STEP_SECONDS } from "./useVideoPlayback";

/** ↑↓ · 휠 한 칸에 바뀌는 소리 크기(0~1). */
const VOLUME_STEP = 0.05;
/** 휠 한 칸에 옮기는 장면 길이(초). 방향키보다 잘게 움직인다. */
const WHEEL_SEEK_SECONDS = 2;
// 트랙패드는 아주 잘게 여러 번 오므로 이만큼 쌓일 때마다 한 칸으로 센다.
const WHEEL_STEP = 60;

// 진행 막대(role="slider")처럼 tabIndex 로 초점을 받는 것도 차례에 넣어야 가두기가 새지 않는다.
const FOCUSABLE_SELECTOR = 'button:not([disabled]), input:not([disabled]), [tabindex]:not([tabindex="-1"])';

/** 지금 들리는 소리 크기. 음소거 중엔 0 에서 센다 — 남은 volume 값에서 세면 ↓ 가 소리를 도로 켠다. */
function readAudibleVolume(video: HTMLVideoElement | null): number {
  return video?.muted ? 0 : (video?.volume ?? 0);
}

interface KeyboardShortcutOptions {
  boxRef: RefObject<HTMLDivElement | null>;
  videoRef: RefObject<HTMLVideoElement | null>;
  close: () => Promise<void>;
  togglePlay: () => void;
  seekBy: (delta: number) => void;
  changeVolume: (value: number) => void;
  toggleMute: () => void;
  toggleFullscreen: () => void;
  scheduleControlsHide: () => void;
  restoreFocus: () => void;
}

/**
 * 유튜브와 같은 단축키(스페이스·K, ←→, ↑↓, M, F, Esc)와 초점 가두기.
 * 모달이 떠 있는 동안 페이지 스크롤을 잠그고, 닫히면 원래 누른 자리로 초점을 돌려준다.
 */
export function useKeyboardShortcuts({
  boxRef,
  videoRef,
  close,
  togglePlay,
  seekBy,
  changeVolume,
  toggleMute,
  toggleFullscreen,
  scheduleControlsHide,
  restoreFocus,
}: KeyboardShortcutOptions) {
  useEffect(() => {
    const previousOverflow = document.body.style.overflow;
    document.body.style.overflow = "hidden";
    boxRef.current?.focus({ preventScroll: true });

    const handleKeyDown = (event: KeyboardEvent) => {
      // Cmd+F(찾기)·Ctrl+R 같은 브라우저 단축키는 그대로 둔다.
      if (event.ctrlKey || event.metaKey || event.altKey) return;
      // 소리 막대 위 방향키는 막대가 처리한다.
      if (event.target instanceof HTMLInputElement && event.key.startsWith("Arrow")) return;
      const key = event.key.toLowerCase();
      if (key === "escape") {
        if (!document.fullscreenElement) {
          event.preventDefault();
          void close();
        }
        return;
      }
      if (key === " " || key === "k") {
        if (event.target instanceof HTMLButtonElement && key === " ") return;
        event.preventDefault();
        togglePlay();
      } else if (key === "arrowright") {
        event.preventDefault();
        seekBy(SEEK_STEP_SECONDS);
      } else if (key === "arrowleft") {
        event.preventDefault();
        seekBy(-SEEK_STEP_SECONDS);
      } else if (key === "arrowup") {
        event.preventDefault();
        changeVolume(readAudibleVolume(videoRef.current) + VOLUME_STEP);
      } else if (key === "arrowdown") {
        event.preventDefault();
        changeVolume(readAudibleVolume(videoRef.current) - VOLUME_STEP);
      } else if (key === "m") {
        event.preventDefault();
        toggleMute();
      } else if (key === "f") {
        event.preventDefault();
        toggleFullscreen();
      } else if (key === "tab" && boxRef.current) {
        const focusable = [...boxRef.current.querySelectorAll<HTMLElement>(FOCUSABLE_SELECTOR)];
        const first = focusable[0];
        const last = focusable[focusable.length - 1];
        if (!first || !last) return;
        if (event.shiftKey && (document.activeElement === first || document.activeElement === boxRef.current)) {
          event.preventDefault();
          last.focus();
        } else if (!event.shiftKey && document.activeElement === last) {
          event.preventDefault();
          first.focus();
        }
      }
    };
    document.addEventListener("keydown", handleKeyDown);
    // 처음엔 조작 막대가 보이는 상태라 숨김 타이머만 건다.
    scheduleControlsHide();
    return () => {
      document.body.style.overflow = previousOverflow;
      document.removeEventListener("keydown", handleKeyDown);
      restoreFocus();
    };
  }, [
    boxRef,
    videoRef,
    close,
    togglePlay,
    seekBy,
    changeVolume,
    toggleMute,
    toggleFullscreen,
    scheduleControlsHide,
    restoreFocus,
  ]);
}

interface WheelControlOptions {
  boxRef: RefObject<HTMLDivElement | null>;
  videoRef: RefObject<HTMLVideoElement | null>;
  seekBy: (delta: number) => void;
  changeVolume: (value: number) => void;
}

// 휠: 영상 위 = 장면 옮기기, 소리 칸 위 = 소리 조절. 막으려면 passive: false 로 직접 달아야 한다.
export function useWheelControl({ boxRef, videoRef, seekBy, changeVolume }: WheelControlOptions) {
  useEffect(() => {
    const element = boxRef.current;
    if (!element) return;
    let accumulated = 0;
    const handleWheel = (event: WheelEvent) => {
      event.preventDefault();
      accumulated += event.deltaY;
      if (Math.abs(accumulated) < WHEEL_STEP) return;
      const direction = Math.sign(accumulated);
      accumulated = 0;
      if (event.target instanceof Element && event.target.closest(".player__volume")) {
        changeVolume(readAudibleVolume(videoRef.current) - direction * VOLUME_STEP); // 위로 굴리면 크게
      } else {
        seekBy(direction * WHEEL_SEEK_SECONDS); // 아래로 굴리면 앞으로
      }
    };
    element.addEventListener("wheel", handleWheel, { passive: false });
    return () => element.removeEventListener("wheel", handleWheel);
  }, [boxRef, videoRef, seekBy, changeVolume]);
}

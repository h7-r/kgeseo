import { Suspense, lazy, useCallback, useEffect, useState, type CSSProperties } from "react";

import { useMouseParallax } from "@/hooks/motion";
import { prefersReducedMotion } from "@/lib/motionPreference";
import { FONT, gradientText } from "@/lib/style";
import { START_GAME, useSiteNavigate } from "@/navigation/routes";
import { useServicePhase, useStartLabel } from "@/services/siteStatus";
import { COLOR, GRADIENT } from "@/styles/tokens";

import HeroVideoFrame from "./HeroVideoFrame";

// three.js 를 첫 번들에서 뺀다. 받는 동안은 같은 포스터가 보인다.
const HeroVideo = lazy(() => import("@/sections/home/HeroVideo"));

const DESCRIPTION = "지역의 전설 속으로 들어가 지워진 기록을 되찾는 1인칭 방탈출 어드벤처";
/**
 * 호버하면 글자가 하나씩 차례로 튀어 오르게 글자마다 칸을 나눈다.
 * 칸이 inline-block 이라 빈칸은 줄지 않는 공백으로 바꿔야 보인다.
 */
const splitLabel = (label: string) => [...label.replace(/ /g, "\u00a0")];

// 예고편이 어떤 이유로든 끝을 알리지 못해도 이 뒤에는 끝 화면을 띄운다(영상은 약 17초).
const TRAILER_SAFETY_MS = 40000;

/** trailer: 예고편이 흐른다 · end: 예고편이 끝나고 잔잔한 반복 영상으로 바뀐다. 글 · 단추는 둘 다에서 보인다. */
type HeroPhase = "trailer" | "end";

interface HeroProps {
  /** 무대 안 세로 자리(px). 머리띠 바로 아래다. */
  top: number;
  /** 무대 px. 창 높이에 맞춰 HeroPin 이 정한다. */
  height: number;
}

/**
 * 첫 화면. 게임 예고편 위에 ESCAPE THE LEGEND 로고 · 설명 · 플레이 단추가 처음부터 떠 있다(영상 안 보고 바로 시작).
 * 예고편이 끝나면 잔잔한 반복 영상으로 바뀐다. 오른쪽 아래 「건너뛰기」로 기다리지 않고 넘길 수 있다.
 * 동작 줄이기는 바로 끝 화면이다. 스크롤로 떠났다 돌아와도 끝 화면을 당겨 띄운다.
 */
export default function Hero({ top, height }: HeroProps) {
  const navigate = useSiteNavigate();
  // 조준선이 가장 많이, 제목은 아주 조금만 움직인다. 글자가 많이 흔들리면 읽기 힘들다.
  const stageRef = useMouseParallax<HTMLElement>(16);
  const [isStill] = useState(prefersReducedMotion);
  const [phase, setPhase] = useState<HeroPhase>(isStill ? "end" : "trailer");
  const isEnded = phase === "end";
  const handleStart = () => navigate(START_GAME);
  const playLabel = splitLabel(useStartLabel("플레이하기"));
  // 종료 뒤엔 안내로 가는 단추라 재생 삼각형을 뗀다
  const isServiceEnded = useServicePhase() === "ended";
  const [canReplay, setCanReplay] = useState(false);
  const [replayKey, setReplayKey] = useState(0);
  const reveal = useCallback(() => setPhase("end"), []);
  const handleEnd = useCallback((isReplayable: boolean) => {
    setCanReplay(isReplayable);
    setPhase("end");
  }, []);
  // 건너뛴 사람은 예고편을 덜 봤다 — 끝 화면에서 다시 볼 수 있게 한다.
  const handleSkip = () => handleEnd(true);
  const handleReplay = () => {
    setPhase("trailer");
    setReplayKey((key) => key + 1);
  };

  useEffect(() => {
    if (isEnded) return;
    const safety = window.setTimeout(reveal, TRAILER_SAFETY_MS);
    // 예고편 도중 아래로 내려갔다가 맨 위로 돌아오면 기다리게 하지 않는다.
    let wasAway = false;
    const handleScroll = () => {
      if (window.scrollY > window.innerHeight * 0.5) wasAway = true;
      else if (wasAway && window.scrollY < window.innerHeight * 0.15) reveal();
    };
    window.addEventListener("scroll", handleScroll, { passive: true });
    return () => {
      window.clearTimeout(safety);
      window.removeEventListener("scroll", handleScroll);
    };
  }, [isEnded, reveal]);

  return (
    <section
      ref={stageRef}
      className="hero"
      data-phase={phase}
      data-still={isStill ? "" : undefined}
      style={{ ...sectionStyle, top: `${top}px`, height: `${height}px` }}
    >
      {/* 제목·조준선(zIndex 1) 뒤(zIndex 0)에 깔린다. */}
      {isStill ? (
        // 동작 줄이기는 끝 화면 그림만 쓴다 — 재생기(three.js)를 받지 않는다.
        <HeroVideoFrame isEnded />
      ) : (
        <Suspense fallback={<HeroVideoFrame isEnded={isEnded} />}>
          <HeroVideo onEnd={handleEnd} replayKey={replayKey} isEnded={isEnded} />
        </Suspense>
      )}

      <div className="u-parallax hero__crosshair" data-depth="1" style={crosshairVerticalStyle} />
      <div className="u-parallax hero__crosshair" data-depth="1" style={crosshairHorizontalStyle} />

      {/* 빈 칸이지만 지우면 아래 제목이 위로 밀린다. */}
      <div style={logoSpacerStyle} />

      {/* ESCAPE 와 THE LEGEND 가 한 칸에 겹쳐 놓여 있다. */}
      <div className="u-parallax" data-depth="0.22" style={logoSlotStyle}>
        {/* 로고만 따로 흔든다 — 바깥 칸의 transform 은 마우스 시차가 쓴다. */}
        <h1 className="hero__logo" style={logoStyle}>
          <span className="u-shine-text u-shine-text--solid" style={escapeTitleStyle}>
            ESCAPE
          </span>
          <span className="u-shine-text u-shine-text--navy" style={legendTitleStyle}>
            THE LEGEND
          </span>
        </h1>
      </div>

      <div className="u-parallax hero__lead" data-depth="0.12" style={descriptionStyle}>
        {/* 그림자 글은 ::before 가 data-text 를 복사해 그린다. 글을 바꿀 땐 두 곳을 같이 바꾼다. */}
        <span className="hero__description" data-text={DESCRIPTION}>
          {DESCRIPTION}
        </span>
      </div>

      <button
        type="button"
        className="button button--gradient-label hero__play"
        style={playButtonStyle}
        onClick={handleStart}
      >
        {!isServiceEnded && (
          <svg width="22" height="26" viewBox="0 0 12 14" aria-hidden="true" style={playIconStyle}>
            <path d="M1 1.2v11.6L11 7z" fill="currentColor" />
          </svg>
        )}
        <span className="button__label hero__play-label">
          {playLabel.map((char, index) => (
            <span key={index} className="hero__play-char" style={{ "--i": index } as CSSProperties}>
              {char}
            </span>
          ))}
        </span>
      </button>

      {!isEnded && (
        <div className="hero__trailer-actions" style={trailerActionsStyle}>
          <button type="button" className="button hero__skip" style={skipButtonStyle} onClick={handleSkip}>
            <span className="button__label">건너뛰기</span>
            <svg width="14" height="14" viewBox="0 0 14 14" aria-hidden="true">
              <path d="M2 2.5 7.5 7 2 11.5zM7.5 2.5 13 7l-5.5 4.5z" fill="currentColor" />
            </svg>
          </button>
        </div>
      )}

      {isEnded && canReplay && (
        <button type="button" className="hero__replay" style={replayButtonStyle} onClick={handleReplay}>
          <span aria-hidden="true">↻</span> 다시 보기
        </button>
      )}
    </section>
  );
}

const sectionStyle: CSSProperties = {
  position: "absolute",
  left: "50%",
  transform: "translateX(-50%)",
  width: "1920px",
  background: "#43587f",
  overflow: "hidden",
  boxSizing: "border-box",
  display: "flex",
  flexDirection: "column",
  alignItems: "center",
  justifyContent: "center",
  transformOrigin: "center 38%",
  willChange: "transform, opacity",
};

const CROSSHAIR_CLEAR = "rgba(46,72,137,0)";
const CROSSHAIR_MID = "rgba(46,72,137,0.25)";

const crosshairVerticalStyle: CSSProperties = {
  position: "absolute",
  left: "50%",
  top: "calc(50% + 20.5px)",
  transform: "translate(-50%, -50%)",
  width: "2px",
  height: "200px",
  borderRadius: "1px",
  background: `linear-gradient(180deg, ${CROSSHAIR_CLEAR} 0%, ${CROSSHAIR_MID} 50%, ${CROSSHAIR_CLEAR} 100%)`,
  pointerEvents: "none",
  zIndex: 1,
};

const crosshairHorizontalStyle: CSSProperties = {
  position: "absolute",
  left: "calc(50% + 20px)",
  top: "calc(50% + 0.5px)",
  transform: "translate(-50%, -50%)",
  width: "200px",
  height: "2px",
  borderRadius: "1px",
  background: `linear-gradient(90deg, ${CROSSHAIR_CLEAR} 0%, ${CROSSHAIR_MID} 50%, ${CROSSHAIR_CLEAR} 100%)`,
  pointerEvents: "none",
  zIndex: 1,
};

const logoSpacerStyle: CSSProperties = {
  width: "74px",
  height: "48px",
  flexShrink: 0,
  position: "relative",
  zIndex: 1,
};

const logoSlotStyle: CSSProperties = {
  position: "relative",
  zIndex: 1,
  width: "470px",
  height: "233.3px",
  flexShrink: 0,
};

const logoStyle: CSSProperties = {
  position: "absolute",
  inset: 0,
  margin: 0,
  fontWeight: "inherit",
};

const titleBaseStyle: CSSProperties = {
  position: "absolute",
  fontFamily: FONT.display,
  fontSize: "130px",
  lineHeight: "130px",
  height: "117px",
  whiteSpace: "nowrap",
};

const escapeTitleStyle: CSSProperties = {
  ...titleBaseStyle,
  left: "86px",
  top: 0,
  width: "298px",
  color: COLOR.textBright,
};

const legendTitleStyle: CSSProperties = {
  ...titleBaseStyle,
  left: 0,
  top: "116.3px",
  width: "470px",
  ...gradientText(GRADIENT.titleBlue),
  textShadow: "0px 0px 40px rgba(46,72,137,0.5)",
};

const descriptionStyle: CSSProperties = {
  fontFamily: FONT.display,
  fontWeight: 400,
  fontSize: "38px",
  lineHeight: "150px",
  // 회색 본부실 영상 위라 흰 글에 짙고 부드러운 그림자를 깐다. 입체감은 바닥에 눕는 그림자(.hero__description)가 준다.
  color: COLOR.textBright,
  textShadow: "0 2px 18px rgba(1,4,10,0.85), 0 0 3px rgba(1,4,10,0.7)",
  whiteSpace: "nowrap",
  flexShrink: 0,
  position: "relative",
  zIndex: 1,
};

// 상시 플레이 단추. 머리띠 · 구석 단추와 같은 알약 모양을 크게 — 영상 위에서도 칸이 보이게 테두리 · 반투명 면 · 푸른 빛.
const playButtonStyle: CSSProperties = {
  display: "inline-flex",
  alignItems: "center",
  gap: "22px",
  marginTop: "28px",
  padding: "22px 64px 22px 54px",
  fontFamily: FONT.display,
  fontWeight: 400,
  fontSize: "40px",
  lineHeight: 1,
  letterSpacing: "9px",
  // 파란 면 위 검정은 2.9:1 로 묻힌다. 흰색이면 5.6:1.
  color: COLOR.white,
  whiteSpace: "nowrap",
  flexShrink: 0,
  borderRadius: "999px",
  border: "1.5px solid rgba(159,178,234,0.6)",
  background: "rgba(6,12,32,0.5)",
  boxShadow: "0 0 36px rgba(58,88,180,0.38), inset 0 0 20px rgba(58,88,180,0.22)",
  cursor: "pointer",
  position: "relative",
  zIndex: 1,
};

// 삼각형은 글자 그라데이션과 따로 — 밝은 쪽 색으로 고정해 둔다.
const playIconStyle: CSSProperties = { color: "#c9d5f5", flexShrink: 0 };

// 오른쪽 아래 단추 자리. 예고편 단추와 끝 화면의 「다시 보기」가 같은 자리를 번갈아 쓴다.
const CORNER_RIGHT = "120px";
const CORNER_BOTTOM = "64px";

// 예고편 동안의 단추 묶음. 영상을 가리지 않게 구석에 둔다.
const trailerActionsStyle: CSSProperties = {
  position: "absolute",
  right: CORNER_RIGHT,
  bottom: CORNER_BOTTOM,
  zIndex: 1,
  display: "flex",
  alignItems: "center",
  gap: "14px",
};

const cornerButtonBase: CSSProperties = {
  display: "inline-flex",
  alignItems: "center",
  gap: "10px",
  height: "52px",
  padding: "0 26px",
  fontFamily: FONT.display,
  fontSize: "20px",
  letterSpacing: "1px",
  whiteSpace: "nowrap",
  borderRadius: "999px",
  cursor: "pointer",
};

const skipButtonStyle: CSSProperties = {
  ...cornerButtonBase,
  color: COLOR.textBright,
  background: "rgba(1,4,10,0.45)",
  border: "1px solid rgba(159,178,234,0.4)",
};

// 끝 화면 오른쪽 아래의 작은 글 단추. 로고·플레이하기와 겨루지 않게 흐리게 둔다.
const replayButtonStyle: CSSProperties = {
  position: "absolute",
  right: CORNER_RIGHT,
  bottom: CORNER_BOTTOM,
  zIndex: 1,
  display: "inline-flex",
  alignItems: "center",
  gap: "10px",
  padding: "10px 18px",
  fontFamily: FONT.display,
  fontSize: "20px",
  letterSpacing: "1px",
  color: COLOR.textBright,
  background: "rgba(1,4,10,0.35)",
  border: "1px solid rgba(159,178,234,0.35)",
  borderRadius: "999px",
  cursor: "pointer",
};

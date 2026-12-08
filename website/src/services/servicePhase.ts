/**
 * 시험운영 단계(웹사이트 쪽 상태). 판정 규칙은 shared/servicePeriod, 서버 답은 siteStatus 가 읽어 여기 넣는다.
 * 경로(navigation/routes)도 이 값을 읽어 게임 시작을 막으므로 경로를 가져오지 않는다(서로 부르면 순환).
 */
import { useEffect, useState } from "react";

import {
  isServiceEndedResponse,
  isServiceEndForced,
  phaseAt,
  previewPhase,
  PREVIEW_PHASE_PARAM,
  type ServicePhase,
} from "../../../shared/servicePeriod";

export type { ServicePhase };

/** 종료 고정 배포본 — 서버 · 시계 · 미리보기 스위치를 보지 않고 늘 종료다(API 서버를 끄는 날 올린다) */
export const IS_SERVICE_END_FORCED = isServiceEndForced(import.meta.env.VITE_SERVICE_ENDED);

/** 서버가 준 단계(없으면 null — 이 PC 시계로 잰다) */
let serverPhase: ServicePhase | null = null;
/** 서버 답으로 「종료」를 알게 됐다(다른 API 의 410 service_ended 포함) — 되돌리지 않는다 */
let isEndedByServer = false;

const SERVICE_PHASE_EVENT = "site:servicephase";

/** 미리보기 확인용 단계 — 운영 주소가 아닐 때만, 처음 연 주소의 ?service-phase= 를 이 탭에 기억한다 */
const PREVIEW_KEY = "waegok.previewServicePhase";

function readPreviewPhase(): ServicePhase | null {
  const fromUrl = previewPhase(window.location);
  try {
    if (fromUrl) sessionStorage.setItem(PREVIEW_KEY, fromUrl);
    const stored = fromUrl ?? sessionStorage.getItem(PREVIEW_KEY);
    // 운영 주소면 기억해 둔 값도 듣지 않는다
    const search = stored ? `?${new URLSearchParams({ [PREVIEW_PHASE_PARAM]: stored })}` : "";
    return previewPhase({ hostname: window.location.hostname, search });
  } catch {
    return fromUrl;
  }
}

/**
 * 지금 단계(동기). 종료 고정 → 미리보기 스위치 → 서버가 알려 준 종료 → 서버 답 → 이 PC 시계 순서.
 * 서버 답을 받기 전에는 이 PC 시계로 잰다 — 닫는 때 전이면 open · ending 이라 화면을 막지 않는다.
 */
export function currentServicePhase(): ServicePhase {
  if (IS_SERVICE_END_FORCED) return "ended";
  const preview = readPreviewPhase();
  if (preview) return preview;
  if (isEndedByServer) return "ended";
  return serverPhase ?? phaseAt(Date.now());
}

export const hasServerEnded = () => isEndedByServer;

/** 값을 바꾸고, 그 결과 단계가 달라졌을 때만 구독자에게 알린다 */
function updateAndNotify(update: () => void) {
  const before = currentServicePhase();
  update();
  if (currentServicePhase() !== before) window.dispatchEvent(new Event(SERVICE_PHASE_EVENT));
}

/** siteStatus 가 서버 답을 받았다 */
export function setServerPhase(phase: ServicePhase | null): void {
  updateAndNotify(() => {
    serverPhase = phase;
    if (phase === "ended") isEndedByServer = true;
  });
}

/** 다른 API 가 410 service_ended 를 돌려줬다 — 바로 종료로 바꾼다 */
export function markServiceEnded(): void {
  updateAndNotify(() => {
    isEndedByServer = true;
  });
}

/**
 * 이 사이트의 API 응답을 지켜본다 — 410 service_ended 를 한 번 받으면 종료로 바꾼다(화면을 옮기는 것은 문지기 몫).
 * 관리자 화면은 같은 앱이지만 문지기가 관리자 주소를 건너뛰므로 영향이 없다. 부팅 때 한 번.
 */
export function watchServiceEnded(): void {
  const originalFetch = window.fetch.bind(window);
  window.fetch = async (...args: Parameters<typeof fetch>) => {
    const response = await originalFetch(...args);
    if (await isServiceEndedResponse(response)) markServiceEnded();
    return response;
  };
}

/** 단계를 구독한다. onMount 는 처음 그릴 때 한 번(서버에 묻기 — siteStatus 가 넘긴다) */
export function useServicePhaseState(onMount?: () => void): ServicePhase {
  const [phase, setPhase] = useState(currentServicePhase);
  useEffect(() => {
    const refresh = () => setPhase(currentServicePhase());
    window.addEventListener(SERVICE_PHASE_EVENT, refresh);
    onMount?.();
    refresh();
    return () => window.removeEventListener(SERVICE_PHASE_EVENT, refresh);
  }, [onMount]);
  return phase;
}

/** 시험 · 미리보기용 */
export function resetServicePhase(): void {
  serverPhase = null;
  isEndedByServer = false;
}

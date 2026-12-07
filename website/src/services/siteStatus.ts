/**
 * 사이트 공개 상태 `GET /api/v1/site/status` — 한 번 읽어 두 가지를 정한다.
 *
 * 1) 점검 모드(관리자 API v0.3 3단계 P3-2 (b)). 관리자가 설정에서 켜면 `maintenance.on`.
 *    웹사이트만 점검 화면(/maintenance)으로 보낸다 — 관리자 주소는 예외(점검을 끌 수 있어야 한다), 게임 · API 는 막지 않는다(미르 11/13).
 *    서버에 못 닿으면 점검으로 보지 않는다(사이트가 멈추는 쪽보다 그냥 보이는 쪽이 낫다).
 * 2) 시험운영 단계(미르 12/1 · 세진 계약 `service.phase` = active · ended). 상태는 servicePhase, 판정 규칙은 shared/servicePeriod.
 *    ended 면 가입 · 로그인 · 마이페이지 · 게임 진입을 종료 안내(/service-end)로 보낸다. 관리자 주소는 예외.
 */
import { useEffect, useState } from "react";
import { useLocation, useNavigate } from "react-router-dom";

import { apiUrl } from "@/config/env";
import { ROUTES, isAdminRoute } from "@/navigation/routes";
import {
  hasServerEnded,
  IS_SERVICE_END_FORCED,
  resetServicePhase,
  setServerPhase,
  useServicePhaseState,
} from "@/services/servicePhase";

import { phaseFromStatus, SERVICE_ENDED_TEXT, SERVICE_PERIOD, type ServicePhase } from "../../../shared/servicePeriod";

export interface MaintenanceState {
  on: boolean;
  message: string;
}

interface SiteStatus {
  maintenance: MaintenanceState;
  readAt: number;
}

let cached: SiteStatus | null = null;
let pending: Promise<SiteStatus> | null = null;

const STATUS_AFTER_SHUTDOWN: SiteStatus = { maintenance: { on: false, message: "" }, readAt: 0 };

/** 닫는 때가 지났는데 서버가 아직 active 라고 했으면 이 간격마다 다시 묻는다(탭을 열어 둔 채 자정을 넘긴 사람) */
const RECHECK_AFTER_END_MS = 30 * 1000;

function fetchSiteStatus(): Promise<SiteStatus> {
  pending ??= fetch(apiUrl("/api/v1/site/status"), { headers: { Accept: "application/json" }, cache: "no-store" })
    .then(async (response) => {
      if (!response.ok) throw new Error(String(response.status));
      const body = (await response.json()) as { maintenance?: Partial<MaintenanceState> };
      setServerPhase(phaseFromStatus(body));
      return { maintenance: { on: Boolean(body.maintenance?.on), message: body.maintenance?.message ?? "" } };
    })
    .catch((): Omit<SiteStatus, "readAt"> => ({ maintenance: { on: false, message: "" } }))
    .then((status) => {
      cached = { ...status, readAt: Date.now() };
      pending = null;
      return cached;
    });
  return pending;
}

/** 한 번 읽어 두고 같은 방문 안에선 다시 묻지 않는다(닫는 때를 넘긴 경우만 다시). 새로고침하면 다시 읽는다. */
function readSiteStatus(): Promise<SiteStatus> {
  // 종료 고정 배포본은 꺼진 서버에 묻지 않는다 — 점검 안내도 없다
  if (IS_SERVICE_END_FORCED) return Promise.resolve(STATUS_AFTER_SHUTDOWN);
  if (!cached) return fetchSiteStatus();
  const isPastEnd = Date.now() >= Date.parse(SERVICE_PERIOD.endsAt);
  if (isPastEnd && !hasServerEnded() && Date.now() - cached.readAt > RECHECK_AFTER_END_MS) return fetchSiteStatus();
  return Promise.resolve(cached);
}

export function readMaintenance(): Promise<MaintenanceState> {
  return readSiteStatus().then((status) => status.maintenance);
}

const askServer = () => void readSiteStatus();

/** 시험운영 단계를 구독한다(처음 그릴 때 서버에 묻고, 답 · 410 을 받으면 다시 그린다) */
export function useServicePhase(): ServicePhase {
  return useServicePhaseState(askServer);
}

/**
 * 본문 「게임 시작」 단추 글자. 종료 뒤엔 「종료 안내 보기」(미르 12/1) — 숨기면 섹션마다 빈자리가 생겨 글자만 바꾼다.
 * 누르면 START_GAME 이 이미 종료 안내로 보낸다.
 */
export function useStartLabel(label: string): string {
  return useServicePhase() === "ended" ? SERVICE_ENDED_TEXT.more : label;
}

/** 시험운영이 끝나면 닫는 화면 — 가입 · 로그인 · 비밀번호 찾기 · 마이페이지 · 게임 시작(서버도 410 으로 닫는다) */
export function isClosedAfterEnd(pathname: string): boolean {
  const closed: readonly string[] = [
    ROUTES.login,
    ROUTES.signup,
    ROUTES.socialOnboarding,
    ROUTES.socialCallback,
    ROUTES.forgotPassword,
    ROUTES.verifyCode,
    ROUTES.resetPassword,
    ROUTES.myPage,
    ROUTES.play,
  ];
  return closed.includes(decodeURIComponent(pathname));
}

/**
 * 점검 중에도 열어 두는 화면. 점검 화면의 「공지 확인하기」가 고객센터(공지)로 가는데, 거기서 다시 점검 화면으로 튕기면
 * 공지를 볼 수 없었다(11/20 점검). 약관 · 처리방침 · 종료 안내도 언제든 볼 수 있어야 한다.
 */
const OPEN_DURING_MAINTENANCE: readonly string[] = [
  ROUTES.maintenance,
  ROUTES.support,
  ROUTES.terms,
  ROUTES.serviceEnd,
];

/** 시험운영이 끝났으면 닫힌 화면에서 종료 안내로, 점검 중이면 점검 화면으로. 화면을 옮길 때마다 · 단계가 바뀔 때 다시 본다. */
export function useSiteStatusRedirect(): void {
  const { pathname } = useLocation();
  const navigate = useNavigate();
  const phase = useServicePhase();
  useEffect(() => {
    if (isAdminRoute(pathname)) return;
    if (phase === "ended" && isClosedAfterEnd(pathname)) {
      navigate(ROUTES.serviceEnd, { replace: true });
      return;
    }
    if (OPEN_DURING_MAINTENANCE.includes(pathname)) return;
    let isActive = true;
    readMaintenance().then((state) => {
      if (isActive && state.on) navigate(ROUTES.maintenance, { replace: true, state: { message: state.message } });
    });
    return () => {
      isActive = false;
    };
  }, [pathname, navigate, phase]);
}

/**
 * 관리자가 점검을 켤 때 적은 안내(예: 「17시까지 점검합니다」). 점검 화면으로 넘어올 때 실어 온 값을 먼저 쓰고,
 * 주소를 직접 열었으면 서버 상태에서 읽는다. 없으면 빈 문자열.
 */
export function useMaintenanceMessage(isEnabled = true): string {
  const { state } = useLocation();
  const carried = (state as { message?: unknown } | null)?.message;
  const [message, setMessage] = useState(typeof carried === "string" ? carried : "");
  useEffect(() => {
    // 다른 오류 화면(관리자 500 포함)에서는 서버 상태를 묻지 않는다
    if (!isEnabled || message) return;
    let isActive = true;
    readMaintenance().then((read) => {
      if (isActive && read.on) setMessage(read.message);
    });
    return () => {
      isActive = false;
    };
  }, [isEnabled, message]);
  return isEnabled ? message.trim() : "";
}

/** 시험 · 미리보기용 — 읽어 둔 값을 버린다 */
export function resetMaintenanceCache(): void {
  cached = null;
  pending = null;
  resetServicePhase();
}

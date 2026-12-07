/**
 * 시험운영 기간 — 웹사이트 · 본편 · 나주가 같은 규칙으로 「지금 열려 있나」를 정한다(미르 12/1).
 *
 * - open   평소
 * - ending 예고 기간(12/15~12/31) — 사이트 위에 종료 예고 띠, 나머지는 평소대로
 * - ended  1/1 00:00(KST)부터 — 가입 · 로그인 · 마이페이지 · 게임 진입을 닫고 종료 안내로 보낸다
 *
 * 닫힘 판정은 서버가 먼저다(`GET /api/v1/site/status` 의 `service.phase` = active · ended). 서버에 못 닿거나 옛 서버라 값이 없으면
 * 이 PC 시계로 같은 날짜를 잰다. 서버의 강제 설정(ended 미리 켜기)도 같은 값으로 온다.
 * API 서버를 끈 뒤에는 그 주소가 무엇을 묻든 410 service_ended 만 돌려준다 — 상태를 물은 답이 그것이어도 종료로 읽는다.
 * 빌드 값 `VITE_SERVICE_ENDED=1` 로 만든 배포본은 서버 · 시계를 보지 않고 늘 닫혀 있다(서버를 끄는 날 올리는 판).
 * 화면만 닫는 것이라 보안 장치가 아니다 — 실제로 막는 것은 서버(410 service_ended)다.
 * 부작용 · 별칭 · import.meta 가 없다 — 세 앱이 상대 경로로 가져다 쓴다(playLoginGate 와 같은 방식).
 */

export type ServicePhase = "open" | "ending" | "ended";

export const SERVICE_PERIOD = {
  /** 예고 띠를 거는 때(12/15 00:00 KST) */
  noticeFrom: "2026-12-15T00:00:00+09:00",
  /** 닫는 때(1/1 00:00 KST) — 처리방침의 시험운영 종료일 12/31 다음 날 */
  endsAt: "2027-01-01T00:00:00+09:00",
} as const;

const PHASES: readonly ServicePhase[] = ["open", "ending", "ended"];

export const isServicePhase = (value: unknown): value is ServicePhase =>
  typeof value === "string" && (PHASES as readonly string[]).includes(value);

/** 이 시각의 단계(서버 답이 없을 때 쓰는 이 PC 판정) */
export function phaseAt(nowMs: number, period: { noticeFrom: string; endsAt: string } = SERVICE_PERIOD): ServicePhase {
  if (nowMs >= Date.parse(period.endsAt)) return "ended";
  if (nowMs >= Date.parse(period.noticeFrom)) return "ending";
  return "open";
}

/**
 * `/site/status` 본문에서 단계를 꺼낸다(세진 12/1 계약 — 서버는 `active` · `ended` 둘만 준다).
 * 예고 띠는 화면만의 일이라 서버 값이 없다 — `active` 면 이 PC 시계로 open · ending 을 가르되 ended 로는 넘기지 않는다
 * (닫는 것은 서버 판정만 따른다). 모르는 값 · 없는 값은 null(그때는 이 PC 시계로 셋 다 잰다).
 */
export function phaseFromStatus(body: unknown, nowMs: number = Date.now()): ServicePhase | null {
  const phase = (body as { service?: { phase?: unknown } } | null)?.service?.phase;
  if (phase === "ended") return "ended";
  if (phase === "active") return phaseAt(nowMs) === "open" ? "open" : "ending";
  return null;
}

/**
 * 미리보기 확인용 — 운영 주소가 아닌 곳(Vercel 미리보기 · 개발 서버)에서만 `?service-phase=ending|ended` 를 듣는다.
 * 운영(k-escape.com)에서는 주소로 단계를 바꿀 수 없다.
 */
export const PREVIEW_PHASE_PARAM = "service-phase";

export function previewPhase(location: { hostname: string; search: string }): ServicePhase | null {
  const host = location.hostname.toLowerCase();
  if (host === "k-escape.com" || host.endsWith(".k-escape.com")) return null;
  const value = new URLSearchParams(location.search).get(PREVIEW_PHASE_PARAM);
  return isServicePhase(value) ? value : null;
}

/**
 * 빌드 값이 「종료 고정」인가 — 앱마다 `import.meta.env.VITE_SERVICE_ENDED` 를 넘긴다(이 파일은 import.meta 를 쓰지 않는다).
 * "1" 만 켠다. 웹사이트는 단계를 늘 ended 로 읽고, 게임 엔트리는 기기 · 그래픽 검사와 베타 기록보다 먼저 종료 안내만 그린다.
 */
export const isServiceEndForced = (flag: string | undefined): boolean => flag === "1";

/**
 * 서버에 단계를 묻는다. 못 닿거나 값이 없으면 null — 부른 쪽이 phaseAt 으로 잰다.
 * 410 service_ended 는 종료다(API 를 끈 뒤 앞단이 모든 주소에 이 답을 준다).
 */
export async function fetchServerPhase(
  apiOrigin: string,
  fetchImpl: typeof fetch = fetch,
  timeoutMs = 8000,
): Promise<ServicePhase | null> {
  const controller = typeof AbortController === "undefined" ? null : new AbortController();
  const timer = controller ? setTimeout(() => controller.abort(), timeoutMs) : null;
  try {
    const response = await fetchImpl(`${apiOrigin}/api/v1/site/status`, {
      headers: { Accept: "application/json" },
      cache: "no-store",
      signal: controller?.signal,
    });
    if (await isServiceEndedResponse(response)) return "ended";
    if (!response.ok) return null;
    return phaseFromStatus(await response.json());
  } catch {
    return null;
  } finally {
    if (timer) clearTimeout(timer);
  }
}

// ── 게임 문지기 ──

export const SERVICE_ENDED_TEXT = {
  title: "시험운영이 종료되었습니다",
  body: "「왜곡」 시험운영은 2026년 12월 31일에 끝났습니다. 그동안 함께해 주셔서 고맙습니다. 데이터 파기와 문의 방법은 홈페이지에서 안내합니다.",
  more: "종료 안내 보기",
} as const;

/** 웹사이트의 종료 안내 화면 */
export function serviceEndPageUrl(siteUrl: string): string {
  return new URL("/service-end", siteUrl).href;
}

/**
 * 게임 엔트리에서 로그인 문지기보다 먼저 — 닫혔으면 안내만 그리고 false(게임 모듈 · 에셋을 받지 않는다).
 * 꺼져 있으면 묻지 않고 true. 미리보기 주소의 `?service-phase=` 도 듣는다.
 */
export async function passServiceGate(
  container: HTMLElement,
  options: {
    enabled: boolean;
    apiOrigin: string;
    siteUrl: string;
    fetchImpl?: typeof fetch;
    now?: () => number;
  },
): Promise<boolean> {
  if (!options.enabled) return true;
  const location = container.ownerDocument?.defaultView?.location;
  const phase =
    (location && previewPhase(location)) ??
    (await fetchServerPhase(options.apiOrigin, options.fetchImpl)) ??
    phaseAt((options.now ?? Date.now)());
  if (phase !== "ended") return true;
  renderServiceEndedNotice(container, options.siteUrl);
  return false;
}

/** 종료 안내 화면 한 장(로그인 안내 renderLoginRequiredNotice 와 같은 모양, 단추는 하나) */
function buildEndedNotice(doc: Document, siteUrl: string): { page: HTMLElement; focus: HTMLElement } {
  const el = <K extends keyof HTMLElementTagNameMap>(tag: K, style: string, text?: string) => {
    const node = doc.createElement(tag);
    node.setAttribute("style", style);
    if (text) node.textContent = text;
    return node;
  };
  const page = el(
    "div",
    "position:fixed;inset:0;display:flex;align-items:center;justify-content:center;padding:24px;box-sizing:border-box;" +
      "background:radial-gradient(120% 80% at 50% 20%,#18233d 0%,#070b16 70%);color:#eef2fb;" +
      "font-family:Pretendard,'Apple SD Gothic Neo','Noto Sans KR',system-ui,sans-serif;overflow:auto",
  );
  page.setAttribute("role", "dialog");
  page.setAttribute("aria-label", SERVICE_ENDED_TEXT.title);
  const card = el(
    "div",
    "width:min(420px,100%);box-sizing:border-box;padding:28px 24px 22px;border-radius:20px;text-align:center;" +
      "background:rgba(16,22,38,.92);border:1px solid rgba(134,166,240,.35);box-shadow:0 18px 48px rgba(0,0,0,.45)",
  );
  card.append(
    el(
      "div",
      "font-size:20px;font-weight:700;line-height:1.4;margin-bottom:10px;word-break:keep-all",
      SERVICE_ENDED_TEXT.title,
    ),
    el(
      "div",
      "font-size:15px;line-height:1.6;color:#b9c3d8;margin-bottom:20px;word-break:keep-all",
      SERVICE_ENDED_TEXT.body,
    ),
  );
  const more = el(
    "button",
    "display:block;width:100%;min-height:48px;margin-top:10px;border-radius:24px;font:600 16px/1 inherit;cursor:pointer;" +
      "border:1px solid #86a6f0;background:#24345c;color:#eef2fb",
    SERVICE_ENDED_TEXT.more,
  );
  more.addEventListener("click", () => doc.defaultView?.location.assign(serviceEndPageUrl(siteUrl)));
  card.append(more);
  page.append(card);
  return { page, focus: more };
}

/**
 * 게임을 받기 전 — 엔트리 자리를 종료 안내로 바꾼다.
 * 상태를 물은 답이 410 이면 API 지킴이(guardApiAfterServiceEnd)가 먼저 덮개를 올려 둔다 — 같은 안내가 두 장 겹치지 않게 걷는다.
 * 이 안내에도 같은 표시를 달아, 뒤늦게 온 410 이 덮개를 또 올리지 않게 한다. 종료 고정 배포본은 엔트리가 이것만 부른다.
 */
export function renderServiceEndedNotice(container: HTMLElement, siteUrl: string) {
  const doc = container.ownerDocument;
  doc.querySelector("[data-service-ended]")?.remove();
  const { page, focus } = buildEndedNotice(doc, siteUrl);
  page.dataset.serviceEnded = "gate";
  container.replaceChildren(page);
  focus.focus();
}

/**
 * 플레이 도중 — 게임 위에 종료 안내를 덮는다(게임 화면은 그대로 두고 맨 위 층에). 마우스 잠금을 풀어야 단추를 누를 수 있다.
 * 두 번 불려도 한 장만.
 */
export function showServiceEndedOverlay(doc: Document, siteUrl: string) {
  if (doc.querySelector("[data-service-ended]")) return;
  const { page, focus } = buildEndedNotice(doc, siteUrl);
  page.dataset.serviceEnded = "";
  page.style.zIndex = "2147483600";
  if (doc.pointerLockElement) doc.exitPointerLock?.();
  doc.body.append(page);
  focus.focus();
}

// ── 플레이 도중의 410 ──

/** 오류 응답이 시험운영 종료(410 service_ended)인가 — 세진 계약 `{"detail": {"code": "service_ended"}}` */
export async function isServiceEndedResponse(response: Response): Promise<boolean> {
  if (response.status !== 410) return false;
  try {
    const body = (await response.clone().json()) as { detail?: { code?: unknown } };
    return body.detail?.code === "service_ended";
  } catch {
    return false;
  }
}

const isApiUrl = (input: Parameters<typeof fetch>[0], base: string) => {
  const raw = typeof input === "string" ? input : input instanceof URL ? input.href : input.url;
  try {
    return new URL(raw, base).pathname.startsWith("/api/");
  } catch {
    return false;
  }
};

/**
 * 게임의 API 요청을 지켜본다(세진 E3) — 410 service_ended 를 한 번 받으면 onEnded 를 한 번 부르고,
 * 그 뒤의 API 요청(자동 저장 · 진행 동기화 · NPC · 베타 기록 · 로비 입장권)은 네트워크로 보내지 않고 같은 410 으로 바로 돌려준다.
 * 부르는 곳마다 따로 끄지 않아도 되게 fetch 한 곳에서 막는다. 에셋(/api 가 아닌 주소)은 건드리지 않는다.
 */
export function guardApiAfterServiceEnd(win: Window, onEnded: () => void): void {
  const original = win.fetch.bind(win);
  let ended = false;
  const endedResponse = () =>
    new Response(JSON.stringify({ detail: { code: "service_ended", message: SERVICE_ENDED_TEXT.title } }), {
      status: 410,
      headers: { "Content-Type": "application/json" },
    });
  win.fetch = async (...args: Parameters<typeof fetch>) => {
    const isApi = isApiUrl(args[0], win.location.href);
    if (ended && isApi) return endedResponse();
    const response = await original(...args);
    if (isApi && !ended && (await isServiceEndedResponse(response))) {
      ended = true;
      onEnded();
    }
    return response;
  };
}

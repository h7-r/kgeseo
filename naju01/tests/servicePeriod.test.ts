// 시험운영 기간(shared/servicePeriod) — 날짜 경계 · 서버 답 해석 · 미리보기 스위치 · 플레이 도중 410 문지기
// · API 서버를 끈 뒤(모든 주소가 410) · 종료 고정 배포본
import assert from "node:assert/strict";
import { test } from "node:test";

import {
  fetchServerPhase,
  guardApiAfterServiceEnd,
  isServiceEndForced,
  passServiceGate,
  phaseAt,
  phaseFromStatus,
  previewPhase,
  serviceEndPageUrl,
  showServiceEndedOverlay,
} from "../../shared/servicePeriod.ts";

const at = (iso: string) => Date.parse(iso);

test("12/15 00:00 KST 부터 예고, 1/1 00:00 KST 부터 종료(정각 포함)", () => {
  assert.equal(phaseAt(at("2026-12-14T23:59:59.999+09:00")), "open");
  assert.equal(phaseAt(at("2026-12-15T00:00:00+09:00")), "ending");
  assert.equal(phaseAt(at("2026-12-31T23:59:59.999+09:00")), "ending");
  assert.equal(phaseAt(at("2027-01-01T00:00:00+09:00")), "ended");
  // UTC 로 적어도 같은 순간
  assert.equal(phaseAt(at("2026-12-31T15:00:00Z")), "ended");
});

test("서버 active · ended(세진 계약) — 닫힘은 서버만 정하고, 예고는 이 PC 날짜로", () => {
  const before = at("2026-12-01T12:00:00+09:00");
  const notice = at("2026-12-20T12:00:00+09:00");
  const after = at("2027-01-01T00:10:00+09:00");
  assert.equal(phaseFromStatus({ service: { phase: "ended" } }, before), "ended"); // 강제 종료
  assert.equal(phaseFromStatus({ service: { phase: "active" } }, before), "open");
  assert.equal(phaseFromStatus({ service: { phase: "active" } }, notice), "ending");
  // PC 시계가 1/1 을 넘겼어도 서버가 active 면 닫지 않는다
  assert.equal(phaseFromStatus({ service: { phase: "active" } }, after), "ending");
  // 옛 서버 · 모르는 값은 null(부른 쪽이 PC 시계로)
  assert.equal(phaseFromStatus({ maintenance: { on: false } }), null);
  assert.equal(phaseFromStatus({ service: { phase: "closing" } }), null);
  assert.equal(phaseFromStatus(null), null);
});

test("미리보기 스위치는 운영 주소에서 듣지 않는다", () => {
  assert.equal(previewPhase({ hostname: "www.k-escape.com", search: "?service-phase=ended" }), null);
  assert.equal(previewPhase({ hostname: "k-escape.com", search: "?service-phase=ended" }), null);
  assert.equal(previewPhase({ hostname: "play.k-escape.com", search: "?service-phase=ended" }), null);
  assert.equal(previewPhase({ hostname: "kgeseo-git-x.vercel.app", search: "?service-phase=ended" }), "ended");
  assert.equal(previewPhase({ hostname: "localhost", search: "?service-phase=ending" }), "ending");
  assert.equal(previewPhase({ hostname: "localhost", search: "?service-phase=closed" }), null);
  assert.equal(previewPhase({ hostname: "localhost", search: "" }), null);
});

const reply = (status: number | "throw", body?: unknown) =>
  (async () => {
    if (status === "throw") throw new TypeError("fetch failed");
    return new Response(JSON.stringify(body ?? {}), { status });
  }) as unknown as typeof fetch;

test("서버에 묻기 — 못 닿거나 오류면 null", async () => {
  assert.equal(await fetchServerPhase("", reply(200, { service: { phase: "ended" } })), "ended");
  assert.equal(await fetchServerPhase("", reply(503)), null);
  assert.equal(await fetchServerPhase("", reply("throw")), null);
});

test("문지기가 꺼져 있으면 묻지 않고 통과", async () => {
  let asked = false;
  const fetchImpl = (async () => {
    asked = true;
    return new Response("{}");
  }) as unknown as typeof fetch;
  assert.equal(await passServiceGate({} as HTMLElement, { enabled: false, apiOrigin: "", siteUrl: "", fetchImpl }), true);
  assert.equal(asked, false);
});

test("종료 안내 주소", () => {
  assert.equal(serviceEndPageUrl("https://www.k-escape.com"), "https://www.k-escape.com/service-end");
});

/** 가짜 창 — fetch 를 바꿔 끼우는 것만 본다 */
function fakeWindow(answer: (url: string) => Response) {
  const calls: string[] = [];
  const win = {
    location: { href: "https://play.k-escape.com/naju01/" },
    fetch: async (input: string) => {
      calls.push(input);
      return answer(input);
    },
  } as unknown as Window;
  return { win, calls };
}

const ended410 = () =>
  new Response(JSON.stringify({ detail: { code: "service_ended", message: "끝" } }), { status: 410 });

test("410 service_ended 를 한 번 받으면 알리고, 그 뒤 API 는 보내지 않는다(에셋은 그대로)", async () => {
  const { win, calls } = fakeWindow((url) => (url.includes("/api/v1/saves") ? ended410() : new Response("{}")));
  let ended = 0;
  guardApiAfterServiceEnd(win, () => ended++);

  assert.equal((await win.fetch("https://api.k-escape.com/api/v1/me")).status, 200);
  assert.equal((await win.fetch("https://api.k-escape.com/api/v1/saves")).status, 410);
  assert.equal(ended, 1);

  const before = calls.length;
  const blocked = await win.fetch("https://api.k-escape.com/api/v1/beta/events", { method: "POST", keepalive: true });
  assert.equal(blocked.status, 410);
  assert.equal(calls.length, before, "종료 뒤 API 는 네트워크로 나가지 않는다");
  assert.equal(ended, 1, "알림은 한 번");

  // 에셋 · 같은 출처 정적 파일은 막지 않는다
  assert.equal((await win.fetch("/models/rock.glb")).status, 200);
  assert.equal(calls.length, before + 1);
});

test("다른 410 · 다른 오류는 종료로 보지 않는다", async () => {
  const { win } = fakeWindow(() => new Response(JSON.stringify({ detail: { code: "gone" } }), { status: 410 }));
  let ended = 0;
  guardApiAfterServiceEnd(win, () => ended++);
  await win.fetch("/api/v1/saves");
  assert.equal(ended, 0);
});

// ── API 서버를 끈 뒤 · 종료 고정 배포본 ──

/** 가짜 문서 — 문지기가 안내를 그렸는지, 먼저 올라온 덮개를 걷었는지만 본다 */
function fakeGatePage(hasOverlay = false) {
  const node = () => ({
    style: {} as Record<string, string>,
    dataset: {} as Record<string, string>,
    textContent: "",
    setAttribute() {},
    append() {},
    addEventListener() {},
    focus() {},
  });
  const state = { drawn: 0, overlayRemoved: 0 };
  const doc = {
    createElement: node,
    querySelector: (selector: string) =>
      hasOverlay && selector === "[data-service-ended]" ? { remove: () => state.overlayRemoved++ } : null,
    defaultView: { location: { hostname: "play.k-escape.com", search: "" } },
  };
  const container = { ownerDocument: doc, replaceChildren: () => state.drawn++ } as unknown as HTMLElement;
  return { container, state };
}

const gateOptions = { enabled: true, apiOrigin: "", siteUrl: "https://www.k-escape.com" };
const DEC_20 = () => at("2026-12-20T12:00:00+09:00");

test("상태를 물은 답이 410 service_ended 면 종료 — 코드 없는 410 · 다른 오류는 모름(null)", async () => {
  assert.equal(await fetchServerPhase("", (async () => ended410()) as unknown as typeof fetch), "ended");
  assert.equal(await fetchServerPhase("", reply(410, {})), null);
  assert.equal(await fetchServerPhase("", reply(410, { detail: { code: "gone" } })), null);
});

test("API 를 끈 뒤(모든 주소가 410) — 이 PC 시계가 12월이어도 문지기가 닫고 안내를 한 장만 그린다", async () => {
  const { container, state } = fakeGatePage(true);
  const fetchImpl = (async () => ended410()) as unknown as typeof fetch;
  assert.equal(await passServiceGate(container, { ...gateOptions, fetchImpl, now: DEC_20 }), false);
  assert.equal(state.drawn, 1);
  assert.equal(state.overlayRemoved, 1, "API 지킴이가 먼저 올린 덮개는 걷는다");
});

test("응답이 없으면 이 PC 시계로 — 12월이면 통과, 1/1 뒤면 닫는다", async () => {
  const dead = reply("throw");
  const open = fakeGatePage();
  assert.equal(await passServiceGate(open.container, { ...gateOptions, fetchImpl: dead, now: DEC_20 }), true);
  assert.equal(open.state.drawn, 0);
  const closed = fakeGatePage();
  const jan2 = () => at("2027-01-02T09:00:00+09:00");
  assert.equal(await passServiceGate(closed.container, { ...gateOptions, fetchImpl: dead, now: jan2 }), false);
  assert.equal(closed.state.drawn, 1);
});

test("종료 고정 값은 1 만 켠다", () => {
  assert.equal(isServiceEndForced("1"), true);
  assert.equal(isServiceEndForced(undefined), false);
  assert.equal(isServiceEndForced("0"), false);
  assert.equal(isServiceEndForced("true"), false);
});

test("문지기 안내가 떠 있으면 뒤늦은 410 이 덮개를 또 올리지 않는다", () => {
  let appended = 0;
  const doc = {
    querySelector: (selector: string) => (selector === "[data-service-ended]" ? {} : null),
    body: { append: () => appended++ },
  } as unknown as Document;
  showServiceEndedOverlay(doc, "https://www.k-escape.com");
  assert.equal(appended, 0);
});

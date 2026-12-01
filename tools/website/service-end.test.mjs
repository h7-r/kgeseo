/**
 * 시험운영 종료(미르 12/1 · 세진 계약) — 웹사이트 쪽.
 * - 1/1 부터 닫는 화면(가입 · 로그인 · 비밀번호 찾기 · 마이페이지 · 게임 시작)과 열어 두는 화면
 * - 410 service_ended 를 받으면 종료로 바뀌고, 게임 시작은 종료 안내로 간다
 * - 일반 회원 /me 410 은 로그아웃으로, 관리자 로그인 410 은 「관리자만」 문구로
 * - 예고 띠 · 안내 글에 「12월 31일까지」와 문의 메일이 있다
 *
 *   npm run web:test
 */
import test, { after, beforeEach } from "node:test";
import assert from "node:assert/strict";
import { fileURLToPath } from "node:url";
import { createServer } from "vite";

const root = fileURLToPath(new URL("../../website", import.meta.url));
const server = await createServer({
  root,
  configFile: `${root}/vite.config.ts`,
  server: { middlewareMode: true, hmr: false },
  logLevel: "silent",
});
after(() => server.close());

// 브라우저 대역 — 운영 주소라 미리보기 스위치는 듣지 않는다
const storage = () => {
  const map = new Map();
  return {
    getItem: (key) => (map.has(key) ? map.get(key) : null),
    setItem: (key, value) => map.set(key, String(value)),
    removeItem: (key) => map.delete(key),
  };
};
globalThis.sessionStorage = storage();
globalThis.localStorage = storage();
globalThis.window = {
  location: { hostname: "www.k-escape.com", search: "", pathname: "/" },
  dispatchEvent: () => true,
  addEventListener: () => {},
  removeEventListener: () => {},
};

const phase = await server.ssrLoadModule("/src/services/servicePhase.ts");
const status = await server.ssrLoadModule("/src/services/siteStatus.ts");
const routes = await server.ssrLoadModule("/src/navigation/routes.ts");
const session = await server.ssrLoadModule("/src/services/session.ts");
const adminSession = await server.ssrLoadModule("/src/admin/api/session.ts");
const text = await server.ssrLoadModule("/src/data/serviceEnd.ts");
const { SUPPORT_EMAIL } = await server.ssrLoadModule("/src/data/contact.ts");
const { isServiceEndedResponse } = await import("../../shared/servicePeriod.ts");

const ended410 = () =>
  new Response(JSON.stringify({ detail: { code: "service_ended", message: "시험운영이 종료되었습니다." } }), {
    status: 410,
    headers: { "Content-Type": "application/json" },
  });

beforeEach(() => phase.resetServicePhase());

test("1/1 부터 닫는 화면과 열어 두는 화면", () => {
  const { ROUTES } = routes;
  for (const path of [
    ROUTES.login,
    ROUTES.signup,
    ROUTES.socialOnboarding,
    ROUTES.forgotPassword,
    ROUTES.verifyCode,
    ROUTES.resetPassword,
    ROUTES.myPage,
    ROUTES.play,
    encodeURI(ROUTES.socialCallback), // 브라우저 주소는 한글이 인코딩돼 온다
  ])
    assert.equal(status.isClosedAfterEnd(path), true, path);
  for (const path of [ROUTES.home, ROUTES.about, ROUTES.terms, ROUTES.support, ROUTES.serviceEnd, ROUTES.admin])
    assert.equal(status.isClosedAfterEnd(path), false, path);
});

test("서버 ended · 다른 API 의 410 service_ended 를 받으면 종료로 바뀐다(되돌아가지 않는다)", async () => {
  phase.setServerPhase("open");
  assert.notEqual(phase.currentServicePhase(), "ended");
  assert.equal(await isServiceEndedResponse(ended410()), true);
  assert.equal(await isServiceEndedResponse(new Response("{}", { status: 410 })), false);
  phase.markServiceEnded();
  assert.equal(phase.currentServicePhase(), "ended");
  phase.setServerPhase("open"); // 늦게 온 옛 답이 종료를 되돌리지 않는다
  assert.equal(phase.currentServicePhase(), "ended");
});

test("종료 뒤 게임 시작은 로그인이 아니라 종료 안내로", async () => {
  phase.markServiceEnded();
  const went = [];
  await routes.launchGame((path) => went.push(path));
  assert.deepEqual(went, [routes.ROUTES.serviceEnd]);
});

test("일반 회원 /me 410 은 로그아웃으로 본다", async () => {
  globalThis.fetch = async () => ended410();
  assert.equal(await session.confirmServerSession(), false);
});

test("관리자 로그인 410 service_ended 는 「관리자만」 실패로(일반 회원 · 틀린 비밀번호를 가르지 않는다)", async () => {
  globalThis.fetch = async () => ended410();
  const result = await adminSession.loginWithPassword("a@example.com", "pw");
  assert.equal(result.ok, false);
  assert.equal(result.failure, "serviceEnded");
});

test("예고 띠 · 안내 글 — 12월 31일까지 할 일과 문의 메일(미르 12/1)", () => {
  assert.match(text.SERVICE_END_TEXT.ending.banner, /데이터 내보내기.*12월 31일까지/);
  assert.match(text.SERVICE_END_TEXT.ending.banner, /회원 탈퇴/);
  const until = text.SERVICE_END_SCHEDULE[0];
  assert.match(until.when, /12월 31일/);
  assert.match(until.what, /데이터 내보내기/);
  assert.match(until.what, /회원 탈퇴/);
  assert.match(until.what, /문의/);
  assert.equal(text.SERVICE_END_CONTACT.email, SUPPORT_EMAIL);
  assert.equal(SUPPORT_EMAIL, "support@k-escape.com");
});

test("종료 뒤 머리띠 — 플레이 · 로그인 단추 대신 「시험운영 종료 안내」 하나(미르 12/1)", async () => {
  const { createElement } = await import("react");
  const { renderToStaticMarkup } = await import("react-dom/server");
  const { default: Header } = await server.ssrLoadModule("/src/layout/Header.tsx");
  const noop = () => {};
  const render = (isServiceEnded, user = null) =>
    renderToStaticMarkup(
      createElement(Header, {
        activeId: "home",
        user,
        isServiceEnded,
        onServiceEnd: noop,
        onAccountClick: noop,
        onPlay: noop,
        onSignOut: noop,
        onSearch: noop,
        onMenuNavigate: noop,
      }),
    );

  const open = render(false);
  assert.match(open, /플레이/);
  assert.match(open, /로그인 · 회원가입/);
  assert.doesNotMatch(open, /시험운영 종료 안내/);

  // 열린 탭에 옛 로그인 정보가 남아 있어도 계정 · 로그아웃 단추는 감춘다
  for (const user of [null, { name: "해랑" }]) {
    const ended = render(true, user);
    assert.match(ended, /시험운영 종료 안내/);
    assert.doesNotMatch(ended, /플레이/);
    assert.doesNotMatch(ended, /로그인 · 회원가입|로그아웃|해랑/);
  }
});

test("종료 뒤 본문 「게임 시작」 단추는 숨기지 않고 글자만 「종료 안내 보기」(미르 12/1)", async () => {
  const { createElement } = await import("react");
  const { renderToStaticMarkup } = await import("react-dom/server");
  const Label = () => status.useStartLabel("지금 플레이하기");
  assert.equal(renderToStaticMarkup(createElement(Label)), "지금 플레이하기");
  phase.markServiceEnded();
  assert.equal(renderToStaticMarkup(createElement(Label)), "종료 안내 보기");
});

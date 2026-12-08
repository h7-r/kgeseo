/**
 * 하위 페이지 모바일판 — 약관 · 소개 · 컬렉션 · 구독 · 고객센터 · 마이페이지 · 검색.
 * 데스크톱판은 1920 무대 좌표로 짜여 있어 그대로 줄이면 글자가 3~7px 가 된다. 같은 데이터(data/*)를 한 단으로 다시 엮는다.
 * 탭은 주소(?tab=)에 두는 데스크톱과 같은 훅(useQueryTab)을 쓴다 — 링크 · 뒤로 가기가 그대로 맞는다.
 */
import { useEffect, useMemo, useRef, useState, type CSSProperties, type ReactNode } from "react";
import { useSearchParams } from "react-router-dom";

import { useActiveTabInView } from "@/components/useActiveTabInView";
import { ABOUT_CONTENT, ABOUT_TABS } from "@/data/about";
import { SUPPORT_EMAIL } from "@/data/contact";
import { SERVICE_END_NOTICES_LINE } from "@/data/serviceEnd";
import { MY_PAGE_CONTENT, MY_PAGE_TABS } from "@/data/myPage";
import { PRICING } from "@/data/pricing";
import { FAQ_ITEMS, SUPPORT_TABS } from "@/data/support";
import { TERMS_TABS } from "@/data/terms";
import { GAMEPLAY_VIDEOS, VIDEOS, type Video } from "@/data/videos";
import { useQueryTab } from "@/hooks/useQueryTab";
import type { MyProgress } from "@/lib/myProgress";
import { searchSite } from "@/lib/searchIndex";
import { FONT } from "@/lib/style";
import { QUERY, ROUTES, START_GAME, useSiteNavigate } from "@/navigation/routes";
import CreditsCard from "@/sections/credits/CreditsCard";
import { useMyInquiries, type MyInquiriesState } from "@/sections/myPage/useMyInquiries";
import { useMyProgress } from "@/sections/myPage/useMyProgress";
import { IS_INQUIRY_API_READY } from "@/sections/support/useInquiryForm";
import TermsTabs from "@/sections/terms/TermsTabs";
import { categoryLabel, formatInquiryDate, inquiryStatusLabel, parseUtc } from "@/services/inquiries";
import {
  fetchNoticeDetail,
  fetchNotices,
  formatNoticeDate,
  noticeCategoryLabel,
  type PublicNotice,
} from "@/services/notices";
import { signOut, useSessionUser } from "@/services/session";
import { useServicePhase } from "@/services/siteStatus";
import { COLOR } from "@/styles/tokens";

import { IS_MOBILE_PLAY_READY } from "./gameStartStore";
import MobileAccountSettings from "./MobileAccountSettings";
import MobileInquiryForm from "./MobileInquiryForm";
import MobilePage from "./MobilePage";
import {
  bodyTextStyle,
  cardStyle,
  eyebrowStyle,
  headingStyle,
  primaryButtonStyle,
  secondaryButtonStyle,
  sectionStyle,
} from "./mobileStyles";

// ── 공용 조각 ──

function PageHeading({ eyebrow, title }: { eyebrow: string; title: string }) {
  return (
    <div style={{ paddingTop: 24 }}>
      <p style={eyebrowStyle}>{eyebrow}</p>
      <h1 style={headingStyle}>{title}</h1>
    </div>
  );
}

/** 옆으로 밀리는 탭 줄 — 누르는 곳 44px */
function Tabs<T extends string>({
  items,
  active,
  onSelect,
}: {
  items: readonly { id: T; label: string }[];
  active: T;
  onSelect: (id: T) => void;
}) {
  const listRef = useRef<HTMLDivElement>(null);
  useActiveTabInView(listRef, active);
  return (
    <div ref={listRef} role="tablist" style={tabRowStyle}>
      {items.map(({ id, label }) => (
        <button
          key={id}
          type="button"
          role="tab"
          aria-selected={id === active}
          style={id === active ? activeTabStyle : tabStyle}
          onClick={() => onSelect(id)}
        >
          {label}
        </button>
      ))}
    </div>
  );
}

/** 눌렀을 때만 받는 기본 플레이어 — 기기 전체 화면 · 소리 조절이 그대로 된다 */
function InlineVideo({ video, caption }: { video: Video; caption?: string }) {
  return (
    <figure style={{ margin: "16px 0 0" }}>
      <video src={video.src} poster={video.poster} controls playsInline preload="none" style={videoStyle} />
      <figcaption style={captionStyle}>{caption ?? video.title}</figcaption>
    </figure>
  );
}

function Rows({ rows }: { rows: readonly (readonly [string, string])[] }) {
  return (
    <dl style={{ margin: "16px 0 0", display: "grid", gap: 10 }}>
      {rows.map(([label, value]) => (
        <div key={label} style={{ ...cardStyle, padding: "12px 14px" }}>
          <dt style={{ fontFamily: FONT.mono, fontSize: "12px", color: COLOR.accent }}>{label}</dt>
          <dd
            style={{
              margin: "4px 0 0",
              fontFamily: FONT.body,
              fontSize: "15px",
              lineHeight: 1.55,
              color: COLOR.textBright,
            }}
          >
            {value}
          </dd>
        </div>
      ))}
    </dl>
  );
}

function Shell({ children }: { children: ReactNode }) {
  return (
    <MobilePage>
      <div style={sectionStyle}>{children}</div>
    </MobilePage>
  );
}

// ── 약관 ──

export function MobileTermsPage() {
  const [tab, setTab] = useQueryTab(TERMS_TABS, "terms");
  return (
    <Shell>
      <PageHeading eyebrow="Brand · Policy" title="약관 및 정책" />
      <div style={{ marginTop: 16 }}>
        <TermsTabs tab={tab} top={0} onTabChange={setTab} isFlow />
      </div>
    </Shell>
  );
}

// ── 크레딧 ──

export function MobileCreditsPage() {
  return (
    <Shell>
      <PageHeading eyebrow="Brand · Credits" title="크레딧" />
      <div style={{ marginTop: 16 }}>
        <CreditsCard isFlow />
      </div>
    </Shell>
  );
}

// ── 게임 소개 ──

/** 휴대폰 조작 — 데스크톱 「조작법」 탭의 키보드 줄 대신 */
const TOUCH_CONTROL_ROWS = [
  ["시작", "「화면을 눌러 시작」 — 휴대폰을 가로로 돌려 플레이합니다"],
  ["이동", "화면 왼쪽을 엄지로 밀기 — 끝까지 밀면 달리기"],
  ["시점", "화면 오른쪽을 끌어 둘러보기 · 「시점」 단추로 1인칭 ↔ 3인칭(복도 · 본부실)"],
  ["점프 · 앉기", "오른쪽 아래 「점프」 · 「앉기」 단추"],
  ["상호작용", "✋ — 조사하기 · 집기 · 내려놓기 · 퍼즐 조작(길게 누르기도 됨)"],
  ["창", "🎒 소지품 · 💡 힌트 · ⚙ 설정 · Ⅱ 멈춤"],
] as const;

export function MobileAboutPage() {
  const [tab, setTab] = useQueryTab(ABOUT_TABS, "overview");
  const content = ABOUT_CONTENT[tab];
  return (
    <Shell>
      <PageHeading eyebrow="About" title="게임 소개" />
      <Tabs items={ABOUT_TABS} active={tab} onSelect={setTab} />
      {/* 휴대폰 조작은 모바일 버전을 열 때 다시 보인다 — 지금은 PC 조작만 */}
      {tab === "controls" && IS_MOBILE_PLAY_READY && (
        <>
          <h2 style={subheadingStyle}>휴대폰</h2>
          <Rows rows={TOUCH_CONTROL_ROWS} />
          <h2 style={subheadingStyle}>PC</h2>
        </>
      )}
      <Rows rows={content.rows} />
      <InlineVideo video={content.video} caption={content.videoCaption} />
      {content.paragraphs.map((paragraph) => (
        <p key={paragraph} style={bodyTextStyle}>
          {paragraph}
        </p>
      ))}
    </Shell>
  );
}

// ── 컬렉션(게임 영상) ──

export function MobileMediaPage() {
  return (
    <Shell>
      <PageHeading eyebrow="Collection" title="게임 영상" />
      <h2 style={subheadingStyle}>나주 · 앙암바위 플레이</h2>
      {Object.values(GAMEPLAY_VIDEOS).map((video) => (
        <InlineVideo key={video.src} video={video} />
      ))}
      <h2 style={subheadingStyle}>다음 지역</h2>
      {Object.values(VIDEOS).map((video) => (
        <InlineVideo key={video.src} video={video} />
      ))}
    </Shell>
  );
}

// ── 구독 ──

/** 데스크톱 카드용 혜택 글은 「• 」로 시작한다. 휴대폰은 목록 점이 따로 있어 뗀다. */
const LEADING_BULLET = /^•\s*/;

export function MobilePricingPage() {
  return (
    <Shell>
      <PageHeading eyebrow="Subscribe" title="구독" />
      {/* 휴대폰은 「구독하기」 창이 없어 같은 안내를 맨 위 한 곳에 둔다. */}
      <p style={{ ...bodyTextStyle, marginTop: 12, color: COLOR.textDim }}>{PRICING.exampleNotice}</p>
      <div style={{ display: "grid", gap: 12, marginTop: 16 }}>
        {PRICING.plans.map((plan) => (
          <article key={plan.name} style={cardStyle}>
            <div style={{ display: "flex", alignItems: "baseline", justifyContent: "space-between", gap: 8 }}>
              <h2 style={{ margin: 0, fontFamily: FONT.display, fontSize: "26px", color: COLOR.textBright }}>
                {plan.name}
              </h2>
              <span style={{ fontFamily: FONT.mono, fontWeight: 700, fontSize: "18px", color: "#7f97d6" }}>
                {plan.price}
              </span>
            </div>
            <p style={{ ...bodyTextStyle, marginTop: 6 }}>{plan.summary}</p>
            <ul style={plainListStyle}>
              {plan.features.map((feature) => (
                <li key={feature}>{feature.replace(LEADING_BULLET, "")}</li>
              ))}
            </ul>
            {plan.extras.length > 0 && (
              <p style={{ ...bodyTextStyle, fontSize: "13px", color: COLOR.accent }}>{plan.extras.join(" · ")}</p>
            )}
          </article>
        ))}
      </div>
      <h2 style={subheadingStyle}>결제 안내</h2>
      <p style={{ ...bodyTextStyle, marginTop: 6 }}>정식 오픈을 가정한 기준 예시입니다.</p>
      <div style={{ display: "grid", gap: 10 }}>
        {PRICING.paymentBoxes.map((box) => (
          <details key={box.id} style={foldCardStyle}>
            <summary style={summaryStyle}>{box.title}</summary>
            <p style={smallTextStyle}>{box.summary}</p>
            <ul style={plainListStyle}>
              {box.lines.map((line) => (
                <li key={line}>{line}</li>
              ))}
            </ul>
          </details>
        ))}
      </div>
      <h2 style={subheadingStyle}>{PRICING.benefitsTitle}</h2>
      <p style={bodyTextStyle}>{PRICING.benefitsIntro}</p>
      <ul style={plainListStyle}>
        {PRICING.benefitPoints.map((point) => (
          <li key={point.text}>
            {point.text} <span style={{ color: COLOR.textDim }}>{point.note}</span>
          </li>
        ))}
      </ul>
    </Shell>
  );
}

// ── 고객센터 ──

type MobileNoticesState = { status: "loading" } | { status: "ready"; items: PublicNotice[] } | { status: "error" };

/**
 * 서버 공지. 못 불러오면 코드에 박아 둔 공지로 대신하지 않고 안내와 문의 메일만 보인다.
 * 제목을 누르면 본문을 받아 펼치고, 한 쪽을 넘으면 「공지 더 보기」로 다음 쪽을 붙인다.
 */
function MobileNotices() {
  const [state, setState] = useState<MobileNoticesState>({ status: "loading" });
  const [page, setPage] = useState(1);
  const [hasMore, setHasMore] = useState(false);
  const [isLoadingMore, setIsLoadingMore] = useState(false);
  useEffect(() => {
    const controller = new AbortController();
    fetchNotices({ page: 1 }, controller.signal)
      .then((first) => {
        setState({ status: "ready", items: first.items });
        setHasMore(first.total_pages > 1);
      })
      .catch(() => {
        if (!controller.signal.aborted) setState({ status: "error" });
      });
    return () => controller.abort();
  }, []);
  const loadMore = async () => {
    if (state.status !== "ready" || isLoadingMore) return;
    setIsLoadingMore(true);
    try {
      const next = await fetchNotices({ page: page + 1 });
      // 쪽 사이에 예약 공지가 게시되거나 고정이 바뀌면 목록이 한 칸 밀려 같은 공지가 또 온다 — id 로 거른다
      setState((previous) => {
        if (previous.status !== "ready") return previous;
        const seen = new Set(previous.items.map((notice) => notice.id));
        return { status: "ready", items: [...previous.items, ...next.items.filter((notice) => !seen.has(notice.id))] };
      });
      setPage(next.page);
      setHasMore(next.page < next.total_pages);
    } catch {
      // 다음 쪽을 못 받으면 단추를 남겨 다시 누르게 한다
    } finally {
      setIsLoadingMore(false);
    }
  };
  if (state.status === "loading") return <p style={noticeNoteStyle}>공지를 불러오는 중입니다…</p>;
  if (state.status === "error") {
    return (
      <p style={noticeNoteStyle}>
        {`공지를 불러오지 못했어요. 잠시 후 다시 시도하거나 ${SUPPORT_EMAIL} 로 알려 주세요.`}
      </p>
    );
  }
  if (state.items.length === 0) return <p style={noticeNoteStyle}>아직 등록된 공지가 없습니다.</p>;
  return (
    <>
      <ul style={{ ...plainListStyle, paddingLeft: 0, listStyle: "none", gap: 10 }}>
        {state.items.map((notice) => (
          <MobileNoticeItem key={notice.id} notice={notice} />
        ))}
      </ul>
      {hasMore && (
        <button
          type="button"
          style={{ ...secondaryButtonStyle, marginTop: 12, width: "100%" }}
          onClick={loadMore}
          disabled={isLoadingMore}
        >
          {isLoadingMore ? "불러오는 중…" : "공지 더 보기"}
        </button>
      )}
    </>
  );
}

/** 공지 한 건. 처음 펼칠 때 본문을 받는다. 관리자가 쓴 글이라 글자로만 그린다(HTML 해석 없음) */
function MobileNoticeItem({ notice }: { notice: PublicNotice }) {
  const [body, setBody] = useState<string | null>(null);
  const [isFailed, setIsFailed] = useState(false);
  // 받는 중에 접었다 다시 펼쳐도 같은 요청을 또 보내지 않는다
  const isLoadingRef = useRef(false);
  const openBody = () => {
    if (body !== null || isLoadingRef.current) return;
    isLoadingRef.current = true;
    // 못 받았던 공지를 다시 펼치면 처음부터 다시 받는다(실패 문구가 남지 않게)
    setIsFailed(false);
    fetchNoticeDetail(notice.id)
      .then((detail) => setBody(detail.body))
      .catch(() => setIsFailed(true))
      .finally(() => {
        isLoadingRef.current = false;
      });
  };
  return (
    <li style={{ ...cardStyle, padding: 0 }}>
      <details onToggle={(event) => event.currentTarget.open && openBody()}>
        <summary style={{ ...summaryStyle, padding: "12px 14px", display: "block" }}>
          <span style={badgeStyle}>{noticeCategoryLabel(notice.category)}</span>
          {notice.is_pinned && <span style={{ ...badgeStyle, marginLeft: 6 }}>고정</span>}
          <div
            style={{ fontFamily: FONT.body, fontSize: "15px", lineHeight: 1.5, color: COLOR.textBright, marginTop: 6 }}
          >
            {notice.title}
          </div>
          <div style={metaLineStyle}>{formatNoticeDate(notice.published_at)}</div>
        </summary>
        <p style={{ ...bodyTextStyle, fontSize: "14px", whiteSpace: "pre-line", margin: 0, padding: "0 14px 14px" }}>
          {body ?? (isFailed ? "본문을 불러오지 못했습니다. 접었다 다시 펼치면 다시 받습니다." : "불러오는 중…")}
        </p>
      </details>
    </li>
  );
}

/** 시험운영이 끝나면 공지 서버도 꺼진다 — 목록 대신 종료 안내 한 줄만(서버에 묻지 않는다) */
function MobileNoticesClosed() {
  const navigate = useSiteNavigate();
  return (
    <div style={{ ...cardStyle, marginTop: 16 }}>
      <p style={{ ...bodyTextStyle, marginTop: 0 }}>{SERVICE_END_NOTICES_LINE}</p>
      <button
        type="button"
        style={{ ...secondaryButtonStyle, marginTop: 12, width: "100%" }}
        onClick={() => navigate(ROUTES.serviceEnd)}
      >
        종료 안내 보기
      </button>
    </div>
  );
}

export function MobileSupportPage() {
  const [tab, setTab] = useQueryTab(SUPPORT_TABS, "notices");
  const isEnded = useServicePhase() === "ended";
  return (
    <Shell>
      <PageHeading eyebrow="Support" title="고객센터" />
      <Tabs items={SUPPORT_TABS} active={tab} onSelect={setTab} />
      {tab === "notices" && (isEnded ? <MobileNoticesClosed /> : <MobileNotices />)}
      {tab === "faq" && (
        <div style={foldListStyle}>
          {FAQ_ITEMS.map((item) => (
            <details key={item.question} style={foldCardStyle}>
              <summary style={summaryStyle}>
                <span style={{ ...badgeStyle, marginRight: 8 }}>{item.category}</span>
                {item.question}
              </summary>
              <p style={smallTextStyle}>{item.answer ?? "답변을 준비하고 있습니다."}</p>
            </details>
          ))}
        </div>
      )}
      {tab === "inquiry" &&
        (IS_INQUIRY_API_READY ? (
          <MobileInquiryForm />
        ) : (
          <div style={{ ...cardStyle, marginTop: 16 }}>
            <p style={{ ...bodyTextStyle, marginTop: 0 }}>
              지금은 메일로 문의를 받고 있습니다. <b>{SUPPORT_EMAIL}</b>으로 보내 주시면 평균 1~2영업일 안에
              답변드립니다.
            </p>
          </div>
        ))}
    </Shell>
  );
}

// ── 마이페이지 ──

export function MobileMyPage() {
  const [tab, setTab] = useQueryTab(MY_PAGE_TABS, "history");
  const user = useSessionUser();
  const navigate = useSiteNavigate();
  // 내 진행 · 업적 · 아이템은 서버의 내 저장본에서(데스크톱과 같은 값)
  const { state: progressState } = useMyProgress(user?.id);
  // 저장이 있을 때만 「이어 하기」 — 데스크톱 ProfileCard 와 같은 기준
  const hasProgress = progressState.status === "ready" && !progressState.progress.isEmpty;
  // 내 문의 — 서버(/me/inquiries), 데스크톱과 같은 훅
  const inquiries = useMyInquiries(user?.id, tab === "inquiries");
  return (
    <Shell>
      <PageHeading eyebrow="My page" title={user ? `${user.name} 님` : "마이페이지"} />
      <div style={{ display: "flex", gap: 10, marginTop: 14 }}>
        <button type="button" style={primaryButtonStyle} onClick={() => navigate(START_GAME)}>
          {hasProgress ? "이어 하기" : "모험 시작하기"}
        </button>
        <button
          type="button"
          style={secondaryButtonStyle}
          onClick={() => {
            signOut();
            navigate(ROUTES.home);
          }}
        >
          로그아웃
        </button>
      </div>
      <Tabs items={MY_PAGE_TABS} active={tab} onSelect={setTab} />
      {(tab === "history" || tab === "achievements" || tab === "items") && (
        <div style={{ marginTop: 16 }}>
          {progressState.status !== "ready" ? (
            <p style={mutedNoteStyle}>
              {progressState.status === "loading"
                ? "내 기록을 불러오는 중입니다…"
                : progressState.status === "signedOut"
                  ? "로그인이 끝났습니다. 다시 로그인하면 내 기록이 보입니다."
                  : "기록을 불러오지 못했습니다. 잠시 후 다시 열어 주세요."}
            </p>
          ) : (
            <MobileProgressRows tab={tab} progress={progressState.progress} />
          )}
        </div>
      )}
      {tab === "inquiries" && <MobileInquiries inquiries={inquiries} />}
      {tab === "account" && <MobileAccountSettings />}
      {tab === "subscription" && <Rows rows={MY_PAGE_CONTENT.subscription.plan} />}
    </Shell>
  );
}

/** 모바일 내 문의 — 데스크톱 InquiriesTab 과 같은 서버 값 · 같은 안내 문구를 줄로 */
function MobileInquiries({ inquiries }: { inquiries: MyInquiriesState }) {
  if (inquiries === "loading") return <p style={inquiryNoteStyle}>내 문의를 불러오는 중입니다…</p>;
  if (inquiries === null) {
    return (
      <p style={inquiryNoteStyle}>
        내 문의를 불러오지 못했습니다. 새로고침해 주세요. 급하면 {SUPPORT_EMAIL} 로 보내 주세요.
      </p>
    );
  }
  if (inquiries.length === 0) {
    return (
      <p style={inquiryNoteStyle}>아직 접수한 문의가 없습니다. 로그인한 채 접수하면 답변을 여기에서 볼 수 있습니다.</p>
    );
  }
  // 접수 번호가 앞에 있어 같은 날 같은 유형이 여럿이어도 줄이 겹치지 않는다. 누르면 내가 쓴 내용과 답변이 펼쳐진다
  return (
    <div style={foldListStyle}>
      {inquiries.map((inquiry) => (
        <details key={inquiry.id} style={foldCardStyle}>
          <summary style={summaryStyle}>
            <span style={{ ...badgeStyle, marginRight: 8 }}>{inquiryStatusLabel(inquiry.status)}</span>
            {inquiry.title}
            <div style={metaLineStyle}>
              {inquiry.number} · {categoryLabel(inquiry.category)} · {formatInquiryDate(parseUtc(inquiry.created_at))}
            </div>
          </summary>
          <p style={{ ...bodyTextStyle, fontSize: "14px", whiteSpace: "pre-line" }}>{inquiry.body}</p>
          {inquiry.replies.length === 0 ? (
            <p style={{ ...bodyTextStyle, fontSize: "13px", color: COLOR.textDim }}>아직 답변이 없습니다.</p>
          ) : (
            inquiry.replies.map((reply) => (
              <div key={`${inquiry.id}:${reply.created_at}`} style={replyStyle}>
                <div style={{ fontFamily: FONT.mono, fontSize: "12px", color: COLOR.accent }}>
                  운영팀 답변 · {formatInquiryDate(parseUtc(reply.created_at))}
                </div>
                <p style={{ ...bodyTextStyle, fontSize: "14px", whiteSpace: "pre-line", marginTop: 6 }}>{reply.body}</p>
              </div>
            ))
          )}
        </details>
      ))}
    </div>
  );
}

/** 모바일 내 진행 · 업적 · 아이템 — 데스크톱 탭과 같은 요약을 줄로 */
function MobileProgressRows({ tab, progress }: { tab: string; progress: MyProgress }) {
  if (tab === "achievements") {
    return (
      <Rows rows={progress.badges.map((badge) => [badge.name, badge.isEarned ? "획득" : badge.condition] as const)} />
    );
  }
  if (tab === "items") {
    const rows = [
      ...progress.caseItems.map((item) => ["사건 소지품", `${item.name} × ${item.count}`] as const),
      ...progress.ownedItems.map((item) => ["계정 아이템", `${item.name} × ${item.quantity}`] as const),
    ];
    return rows.length ? <Rows rows={rows} /> : <p style={mutedNoteStyle}>아직 가진 물건이 없습니다.</p>;
  }
  const naju = progress.naju;
  return (
    <>
      <Rows
        rows={[
          ["지금 위치", progress.journey.find((step) => step.state === "current")?.name ?? "출발 전"],
          [
            "나주 앙암바위",
            naju ? `${naju.percent}% · ${naju.isCleared ? "해결" : `지금 ${naju.stageName}`}` : "출동 전",
          ],
          ["마지막 저장", progress.savedAt ? progress.savedAt.toLocaleString("ko-KR") : "없음"],
        ]}
      />
      {naju && (
        <>
          <h2 style={subheadingStyle}>스테이지</h2>
          <Rows
            rows={naju.stages.map(
              (stage) => [stage.name, stage.done >= stage.total ? "✓ 완료" : `${stage.done} / ${stage.total}`] as const,
            )}
          />
        </>
      )}
    </>
  );
}

// ── 검색 ──

const POPULAR_QUERIES = ["앙암바위", "나주", "구독", "환불", "비밀번호", "조작법", "개인정보"];

export function MobileSearchPage() {
  const [params, setParams] = useSearchParams();
  const navigate = useSiteNavigate();
  const query = params.get(QUERY.search) ?? "";
  const [draft, setDraft] = useState(query);
  const [syncedQuery, setSyncedQuery] = useState(query);
  if (syncedQuery !== query) {
    setSyncedQuery(query);
    setDraft(query);
  }
  const results = useMemo(() => searchSite(query), [query]);
  const submitQuery = (text: string) => {
    const trimmedQuery = text.trim();
    if (trimmedQuery) setParams({ [QUERY.search]: trimmedQuery });
  };
  return (
    <Shell>
      <PageHeading eyebrow="Search" title="찾기" />
      <form
        style={{ display: "flex", gap: 8, marginTop: 16 }}
        onSubmit={(event) => {
          event.preventDefault();
          submitQuery(draft);
        }}
      >
        <input
          type="search"
          value={draft}
          onChange={(event) => setDraft(event.target.value)}
          placeholder="무엇을 찾으세요?"
          aria-label="검색어"
          enterKeyHint="search"
          style={inputStyle}
        />
        <button type="submit" style={primaryButtonStyle}>
          찾기
        </button>
      </form>
      {query && (
        <p style={smallTextStyle}>
          「{query}」 검색 결과 {results.length}건
        </p>
      )}
      <div style={{ display: "grid", gap: 10, marginTop: 12 }}>
        {results.map((result) => (
          <button
            key={`${result.section}-${result.title}`}
            type="button"
            style={{ ...cardStyle, textAlign: "left", cursor: "pointer" }}
            onClick={() => navigate(result.path)}
          >
            <span style={badgeStyle}>{result.section}</span>
            <div
              style={{
                fontFamily: FONT.body,
                fontWeight: 700,
                fontSize: "16px",
                color: COLOR.textBright,
                marginTop: 6,
              }}
            >
              {result.title}
            </div>
            <div
              style={{
                fontFamily: FONT.body,
                fontSize: "14px",
                lineHeight: 1.55,
                color: COLOR.textMuted,
                marginTop: 4,
              }}
            >
              {result.snippet}
            </div>
          </button>
        ))}
      </div>
      {(!query || results.length === 0) && (
        <div style={{ display: "flex", flexWrap: "wrap", gap: 8, marginTop: 20 }}>
          {POPULAR_QUERIES.map((word) => (
            <button
              key={word}
              type="button"
              style={{ ...secondaryButtonStyle, minHeight: 44 }}
              onClick={() => {
                setDraft(word);
                submitQuery(word);
              }}
            >
              {word}
            </button>
          ))}
        </div>
      )}
    </Shell>
  );
}

// ── 스타일 ──

const tabRowStyle: CSSProperties = {
  display: "flex",
  gap: 8,
  marginTop: 18,
  overflowX: "auto",
  paddingBottom: 4,
  WebkitOverflowScrolling: "touch",
};
const tabStyle: CSSProperties = {
  flexShrink: 0,
  minHeight: 44,
  padding: "0 16px",
  borderRadius: 999,
  border: `1px solid ${COLOR.border}`,
  background: COLOR.surface,
  color: COLOR.textMuted,
  fontFamily: FONT.body,
  fontSize: "14px",
  whiteSpace: "nowrap",
  cursor: "pointer",
};
const activeTabStyle: CSSProperties = {
  ...tabStyle,
  background: COLOR.navy,
  color: COLOR.white,
  borderColor: COLOR.navy,
};
const subheadingStyle: CSSProperties = {
  margin: "28px 0 0",
  fontFamily: FONT.body,
  fontWeight: 700,
  fontSize: "18px",
  color: COLOR.textBright,
};
const videoStyle: CSSProperties = { width: "100%", aspectRatio: "16 / 9", borderRadius: 14, background: COLOR.black };
const captionStyle: CSSProperties = { marginTop: 6, fontFamily: FONT.mono, fontSize: "12px", color: COLOR.textSubtle };
const plainListStyle: CSSProperties = {
  margin: "10px 0 0",
  paddingLeft: 18,
  display: "grid",
  gap: 6,
  fontFamily: FONT.body,
  fontSize: "14px",
  lineHeight: 1.55,
  color: COLOR.textMuted,
};
const summaryStyle: CSSProperties = {
  minHeight: 28,
  fontFamily: FONT.body,
  fontWeight: 600,
  fontSize: "15px",
  lineHeight: 1.5,
  color: COLOR.textBright,
  cursor: "pointer",
};
const badgeStyle: CSSProperties = {
  display: "inline-block",
  padding: "2px 8px",
  borderRadius: 999,
  border: `1px solid ${COLOR.border}`,
  fontFamily: FONT.mono,
  fontSize: "12px",
  color: COLOR.textMuted,
};
const foldCardStyle: CSSProperties = { ...cardStyle, padding: "14px 16px" };
const foldListStyle: CSSProperties = { display: "grid", gap: 10, marginTop: 16 };
const smallTextStyle: CSSProperties = { ...bodyTextStyle, fontSize: "14px" };
const mutedNoteStyle: CSSProperties = { ...smallTextStyle, color: COLOR.textMuted };
const inquiryNoteStyle: CSSProperties = { ...mutedNoteStyle, marginTop: 16 };
const noticeNoteStyle: CSSProperties = {
  fontFamily: FONT.body,
  fontSize: "14px",
  lineHeight: 1.6,
  color: COLOR.textMuted,
  margin: "16px 0 0",
};
const metaLineStyle: CSSProperties = { fontFamily: FONT.mono, fontSize: "12px", color: COLOR.textDim, marginTop: 4 };
const replyStyle: CSSProperties = {
  marginTop: 12,
  padding: "12px 14px",
  borderRadius: 12,
  background: "rgba(8,22,61,0.55)",
  border: `1px solid ${COLOR.border}`,
};
const inputStyle: CSSProperties = {
  flex: 1,
  minWidth: 0,
  height: 48,
  padding: "0 14px",
  boxSizing: "border-box",
  borderRadius: 12,
  border: `1px solid ${COLOR.border}`,
  background: COLOR.surface,
  color: COLOR.textBright,
  fontFamily: FONT.body,
  fontSize: "16px",
};

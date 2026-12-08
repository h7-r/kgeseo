import { DESIGN_WIDTH, offsetTopWithinStage, STAGE_INNER_SELECTOR } from "@/lib/layout";
import { PAGE_CHANGE_EVENT } from "@/lib/pageEvents";

import { JOURNEY_SECTIONS, journeyInput } from "./journey";

// 홈 스크롤 → 필름 진행도. 문서 전체 비율로 잡으면 핀 구간·긴 구역 때문에 필름이 구역과 어긋난다.
// 구역이 화면 가운데 오는 실제 스크롤 자리를 재서 JOURNEY_SECTIONS 의 진행도와 짝짓는다.

/** 스크롤 자리와 진행도를 짝지은 매듭. 매듭 사이는 곧게 잇는다. */
interface Knot {
  scroll: number;
  progress: number;
}

interface Measured {
  knots: Knot[];
  /** 구역이 바뀌는 스크롤 자리(JOURNEY_SECTIONS 순서의 사이사이). */
  boundaries: number[];
}

function measure(): Measured | null {
  const stage = document.querySelector<HTMLElement>(STAGE_INNER_SELECTOR);
  if (!stage) return null;
  const viewportHeight = window.innerHeight;
  const stageRect = stage.getBoundingClientRect();
  const scale = stageRect.width / (stage.offsetWidth || DESIGN_WIDTH);
  const stageTop = stageRect.top + window.scrollY;

  const knots: Knot[] = [{ scroll: 0, progress: 0 }];
  const middles: number[] = [];
  for (const section of JOURNEY_SECTIONS) {
    const element = stage.querySelector<HTMLElement>(`[data-section="${section.id}"]`);
    if (!element) return null;
    // usePinnedReveal 과 같은 기준 — 덩이 가운데가 화면 가운데 오는 순간.
    const center = Math.round(
      stageTop + (offsetTopWithinStage(element, stage) + element.offsetHeight / 2) * scale - viewportHeight / 2,
    );
    if (typeof section.at === "number") {
      knots.push({ scroll: center, progress: section.at });
      middles.push(center);
    } else {
      const end = center + Math.round((section.pinLength ?? 0) * scale);
      knots.push({ scroll: center, progress: section.at[0] }, { scroll: end, progress: section.at[1] });
      middles.push((center + end) / 2);
    }
  }
  const maxScroll = Math.max(
    document.documentElement.scrollHeight - viewportHeight,
    knots[knots.length - 1].scroll + 1,
  );
  knots.push({ scroll: maxScroll, progress: 1 });

  const boundaries = middles.slice(1).map((middle, index) => (middles[index] + middle) / 2);
  return { knots, boundaries };
}

function progressAt(knots: readonly Knot[], scroll: number): number {
  for (let i = 1; i < knots.length; i += 1) {
    const from = knots[i - 1];
    const to = knots[i];
    if (scroll <= to.scroll) {
      const ratio = Math.max(0, (scroll - from.scroll) / Math.max(1, to.scroll - from.scroll));
      return from.progress + (to.progress - from.progress) * ratio;
    }
  }
  return 1;
}

/**
 * 홈 스크롤을 journeyInput 에 옮겨 쓰기 시작한다. 돌려준 함수로 멈춘다.
 * 자리는 크기가 바뀔 때만 다시 잰다 — 스크롤마다 재면 강제 레이아웃이 난다.
 */
export function followHomeScroll(onChange: () => void): () => void {
  let measured: Measured | null = null;
  let isDirty = true;
  let frame = 0;

  const update = () => {
    frame = 0;
    if (isDirty) {
      measured = measure();
      isDirty = false;
    }
    if (!measured) return;
    const scrollY = window.scrollY;
    journeyInput.progress = progressAt(measured.knots, scrollY);
    journeyInput.section = Math.min(
      JOURNEY_SECTIONS.length - 1,
      measured.boundaries.filter((boundary) => scrollY >= boundary).length,
    );
    onChange();
  };
  const schedule = () => {
    if (!frame) frame = requestAnimationFrame(update);
  };
  const remeasure = () => {
    isDirty = true;
    schedule();
  };

  // 위쪽 영상·글꼴이 늦게 와 무대 높이가 바뀌어도 다시 잰다.
  const resizeObserver = new ResizeObserver(remeasure);
  resizeObserver.observe(document.body);
  window.addEventListener("scroll", schedule, { passive: true });
  window.addEventListener("resize", remeasure);
  window.addEventListener(PAGE_CHANGE_EVENT, remeasure);
  update();

  return () => {
    if (frame) cancelAnimationFrame(frame);
    resizeObserver.disconnect();
    window.removeEventListener("scroll", schedule);
    window.removeEventListener("resize", remeasure);
    window.removeEventListener(PAGE_CHANGE_EVENT, remeasure);
  };
}

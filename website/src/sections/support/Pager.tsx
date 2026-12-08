import type { CSSProperties } from "react";

import { activePageStyle, inactivePageStyle } from "@/components/pagerStyles";
import { COLOR } from "@/styles/tokens";

interface PagerProps {
  page: number;
  pageCount: number;
  onChange: (page: number) => void;
}

/** 게임 소개 쪽번호와 같은 모양. 첫·끝 쪽에서는 화살표를 끈다. */
export default function Pager({ page, pageCount, onChange }: PagerProps) {
  const hasPrevious = page > 1;
  const hasNext = page < pageCount;

  return (
    <div style={pagerStyle}>
      <button
        type="button"
        className="carousel-arrow carousel-arrow--prev"
        disabled={!hasPrevious}
        onClick={() => onChange(page - 1)}
        aria-label="이전 쪽"
      >
        ‹
      </button>
      {Array.from({ length: pageCount }, (_, index) => index + 1).map((pageNumber) => {
        const isCurrent = pageNumber === page;
        return (
          <button
            key={pageNumber}
            type="button"
            className={isCurrent ? "pager__page is-active" : "pager__page"}
            style={isCurrent ? activePageStyle : whitePageStyle}
            onClick={() => onChange(pageNumber)}
            aria-label={`${pageNumber}쪽`}
            aria-current={isCurrent ? "page" : undefined}
          >
            {pageNumber}
          </button>
        );
      })}
      <button
        type="button"
        className="carousel-arrow carousel-arrow--next"
        disabled={!hasNext}
        onClick={() => onChange(page + 1)}
        aria-label="다음 쪽"
      >
        ›
      </button>
    </div>
  );
}

const pagerStyle: CSSProperties = {
  display: "flex",
  gap: "12px",
  alignItems: "center",
  justifyContent: "center",
  width: "100%",
  paddingTop: "32px",
  paddingBottom: "16px",
};
// 인라인 흰 바탕이 .pager__page:active 의 옅은 물듦을 덮는다. 게임 소개 쪽번호와 다른 점이다.
const whitePageStyle: CSSProperties = { ...inactivePageStyle, background: COLOR.white };

import { useRef, useState, type KeyboardEvent, type PointerEvent } from "react";

import { formatNumber } from "../lib/format";
import { MARGIN, labelStride, niceScale, useElementWidth, type Point } from "./chartScale";

interface LineChartProps {
  /** 읽어 주는 이름 */
  label: string;
  series: { name: string; points: Point[] };
  /** 회색 점선으로 함께 그리는 비교 선 */
  compare?: { name: string; points: Point[] };
  unit: string;
  xAxisLabel: string;
  height?: number;
}

/** 꺾은선. 값 사이를 곧게 이어 없는 굴곡을 만들지 않는다. */
export default function LineChart({ label, series, compare, unit, xAxisLabel, height = 240 }: LineChartProps) {
  const boxRef = useRef<HTMLDivElement>(null);
  const width = useElementWidth(boxRef);
  const [activeIndex, setActiveIndex] = useState<number | null>(null);

  const points = series.points;
  const count = points.length;
  const values = points.map((point) => point.value);
  const maxValue = Math.max(...values, ...(compare?.points.map((point) => point.value) ?? [0]));
  const { top, ticks } = niceScale(maxValue);
  const innerWidth = Math.max(0, width - MARGIN.left - MARGIN.right);
  const innerHeight = height - MARGIN.top - MARGIN.bottom;
  const x = (index: number) => MARGIN.left + (count > 1 ? (index * innerWidth) / (count - 1) : innerWidth / 2);
  const baseline = MARGIN.top + innerHeight;
  const y = (value: number) => baseline - (value / top) * innerHeight;
  const buildPath = (line: Point[]) =>
    line.map((point, index) => `${index ? "L" : "M"}${x(index).toFixed(1)},${y(point.value).toFixed(1)}`).join("");
  const stride = labelStride(count, Math.max(2, Math.floor(innerWidth / 72)));

  const clampIndex = (index: number) => Math.min(count - 1, Math.max(0, index));
  const handlePointerMove = (event: PointerEvent<SVGSVGElement>) => {
    const left = event.currentTarget.getBoundingClientRect().left;
    const ratio = (event.clientX - left - MARGIN.left) / (innerWidth || 1);
    setActiveIndex(clampIndex(Math.round(ratio * (count - 1))));
  };
  const handleKeyDown = (event: KeyboardEvent<SVGSVGElement>) => {
    const step = event.key === "ArrowRight" ? 1 : event.key === "ArrowLeft" ? -1 : 0;
    if (!step) return;
    event.preventDefault();
    // 아무 값도 안 짚은 채 누르면 마지막 값부터 읽는다
    setActiveIndex((current) => (current === null ? clampIndex(count - 1) : clampIndex(current + step)));
  };

  const summary = `${label}. ${points[0]?.label ?? ""}부터 ${points.at(-1)?.label ?? ""}까지 ${count}개 값, 가장 낮은 값 ${formatNumber(Math.min(...values))}${unit}, 가장 높은 값 ${formatNumber(Math.max(...values))}${unit}. 화살표 키로 값을 읽습니다.`;
  const activePoint = activeIndex === null ? null : points[activeIndex];

  return (
    <div ref={boxRef} className="adm-chart">
      {width > 0 && count > 0 && (
        <svg
          width={width}
          height={height}
          role="img"
          aria-label={summary}
          tabIndex={0}
          className="adm-chart__svg"
          onPointerMove={handlePointerMove}
          onPointerLeave={() => setActiveIndex(null)}
          onKeyDown={handleKeyDown}
          onBlur={() => setActiveIndex(null)}
        >
          <text x={MARGIN.left - 8} y={14} className="adm-chart__axis-name" textAnchor="end">
            ({unit})
          </text>
          {ticks.map((tick) => (
            <g key={tick}>
              <line x1={MARGIN.left} x2={width - MARGIN.right} y1={y(tick)} y2={y(tick)} className="adm-chart__grid" />
              <text x={MARGIN.left - 8} y={y(tick) + 4} textAnchor="end" className="adm-chart__tick">
                {formatNumber(tick)}
              </text>
            </g>
          ))}
          {points.map((point, index) =>
            index === count - 1 || (index % stride === 0 && count - 1 - index >= stride * 0.6) ? (
              <text
                key={point.label}
                x={x(index)}
                y={height - MARGIN.bottom + 18}
                textAnchor="middle"
                className="adm-chart__tick"
              >
                {point.label}
              </text>
            ) : null,
          )}
          <text x={MARGIN.left + innerWidth / 2} y={height - 6} textAnchor="middle" className="adm-chart__axis-name">
            {xAxisLabel}
          </text>
          {compare && <path d={buildPath(compare.points)} className="adm-chart__compare" />}
          <path d={buildPath(points)} className="adm-chart__line" />
          {activePoint && activeIndex !== null && (
            <g>
              <line
                x1={x(activeIndex)}
                x2={x(activeIndex)}
                y1={MARGIN.top}
                y2={baseline}
                className="adm-chart__guide"
              />
              <circle cx={x(activeIndex)} cy={y(activePoint.value)} r={4} className="adm-chart__dot" />
            </g>
          )}
        </svg>
      )}
      {activePoint && activeIndex !== null && (
        <div
          className="adm-chart__tip"
          style={{ left: Math.min(x(activeIndex), width - 120), top: Math.max(0, y(activePoint.value) - 56) }}
          aria-hidden="true"
        >
          <span className="adm-chart__tip-label">{activePoint.label}</span>
          <span>
            {series.name} <b>{formatNumber(activePoint.value)}</b>
            {unit}
          </span>
          {compare?.points[activeIndex] && (
            <span className="adm-chart__tip-compare">
              {compare.name} {formatNumber(compare.points[activeIndex].value)}
              {unit}
            </span>
          )}
        </div>
      )}
      {compare && (
        <ul className="adm-legend">
          <li>
            <i className="adm-legend__swatch is-main" /> {series.name}
          </li>
          <li>
            <i className="adm-legend__swatch is-compare" /> {compare.name}
          </li>
        </ul>
      )}
    </div>
  );
}

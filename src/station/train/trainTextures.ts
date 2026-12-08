import type * as THREE from "three";

import { createRandom } from "@/engine/random";
import { drawGrain, makeCachedCanvasTexture } from "@/engine/textures/canvas";

export interface TrainDoorTextureOptions {
  /** 손잡이 가운데 — 패널 안 0=왼쪽, 1=오른쪽 */
  handleX?: number;
  /** 손잡이 가운데 높이(0=위, 1=아래) */
  handleY?: number;
  handleWidth?: number;
  handleHeight?: number;
  /** 좌우 문틀 폭(각각). 판은 차체 구멍에 묶여 못 줄이니 문틀로 밝은 면을 좁혀 보이게 한다 */
  frameWidth?: number;
  frameColor?: string;
  /** 얼룩·기스 세기(0=깨끗) */
  wear?: number;
}

// 문 비율(폭 0.447 : 높이 0.655)
const DOOR_TEXTURE_WIDTH = 384;
const DOOR_TEXTURE_HEIGHT = 562;

/**
 * 낡은 강철 미닫이 문. 플러시 패널 + 파묻힌 손잡이 포켓 + 아래 킥패널 이음선.
 * 색은 재질 color 가 입히므로 밝은 중립색으로 그린다. 한 짝을 0~1 UV 로 덮어 타일 반복이 없다.
 */
export function makeTrainDoorTexture(
  seed = 1,
  {
    handleX = 0.78,
    handleY = 0.53,
    handleWidth = 0.072,
    handleHeight = 0.15,
    frameWidth = 0.1,
    frameColor = "#1c2027",
    wear = 1,
  }: TrainDoorTextureOptions = {},
): THREE.CanvasTexture {
  const key = `trainDoor|${seed}|${[handleX, handleY, handleWidth, handleHeight, frameWidth, wear]
    .map((v) => v.toFixed(3))
    .join(",")}|${frameColor}`;

  return makeCachedCanvasTexture(
    key,
    (g, W, H) => {
      const random = createRandom(seed * 977 + 41);

      // 문 면(밝은 패널)이 차지하는 좌우 범위 — 양옆은 문틀이 먹는다.
      const jambWidth = W * frameWidth;
      const panelLeft = jambWidth;
      const panelRight = W - jambWidth;
      const panelWidth = panelRight - panelLeft;

      // ① 바탕 — 밝은 중립 강철
      g.fillStyle = "#d7dae0";
      g.fillRect(0, 0, W, H);
      for (let x = 0; x < W; x += 2) {
        const v = (random() - 0.5) * 8;
        g.fillStyle = `rgba(${Math.round(196 + v)},${Math.round(200 + v)},${Math.round(206 + v)},0.16)`;
        g.fillRect(x, 0, 1, H);
      }
      // 위에서 비스듬히 떨어지는 금속 광택
      const sheen = g.createLinearGradient(0, 0, W * 0.7, H);
      sheen.addColorStop(0, "rgba(255,255,255,0.1)");
      sheen.addColorStop(0.35, "rgba(255,255,255,0.03)");
      sheen.addColorStop(0.55, "rgba(0,0,0,0.03)");
      sheen.addColorStop(1, "rgba(0,0,0,0.08)");
      g.fillStyle = sheen;
      g.fillRect(0, 0, W, H);
      for (let i = 0; i < 20; i++) {
        const cx = panelLeft + random() * panelWidth;
        const cy = random() * H;
        const r = 60 + random() * 140;
        const tone = random() < 0.5 ? "255,255,255" : "40,44,52";
        const gradient = g.createRadialGradient(cx, cy, 0, cx, cy, r);
        gradient.addColorStop(0, `rgba(${tone},${(0.03 + random() * 0.06).toFixed(3)})`);
        gradient.addColorStop(1, `rgba(${tone},0)`);
        g.fillStyle = gradient;
        g.fillRect(cx - r, cy - r, r * 2, r * 2);
      }

      // ② 아래 킥패널 이음선 — 패널 안쪽만
      const kickY = H * 0.82;
      g.strokeStyle = "rgba(30,33,39,0.42)";
      g.lineWidth = 2.5;
      g.beginPath();
      g.moveTo(panelLeft + 4, kickY);
      g.lineTo(panelRight - 4, kickY);
      g.stroke();
      g.strokeStyle = "rgba(255,255,255,0.28)";
      g.lineWidth = 1.3;
      g.beginPath();
      g.moveTo(panelLeft + 4, kickY + 2.6);
      g.lineTo(panelRight - 4, kickY + 2.6);
      g.stroke();

      // ③ 파묻힌 손잡이 포켓
      const roundRect = (x: number, y: number, w: number, h: number, r: number) => {
        g.beginPath();
        g.moveTo(x + r, y);
        g.arcTo(x + w, y, x + w, y + h, r);
        g.arcTo(x + w, y + h, x, y + h, r);
        g.arcTo(x, y + h, x, y, r);
        g.arcTo(x, y, x + w, y, r);
        g.closePath();
      };
      const pocketWidth = W * handleWidth;
      const pocketHeight = H * handleHeight;
      const pocketRadius = 9;
      const pocketX = panelLeft + panelWidth * handleX - pocketWidth / 2;
      const pocketY = H * handleY - pocketHeight / 2;
      const pocket = g.createLinearGradient(0, pocketY, 0, pocketY + pocketHeight);
      pocket.addColorStop(0, "rgba(20,22,27,0.9)");
      pocket.addColorStop(1, "rgba(48,52,60,0.6)");
      roundRect(pocketX, pocketY, pocketWidth, pocketHeight, pocketRadius);
      g.fillStyle = pocket;
      g.fill();
      roundRect(pocketX, pocketY, pocketWidth, pocketHeight, pocketRadius);
      g.strokeStyle = "rgba(14,16,21,0.7)";
      g.lineWidth = 2.4;
      g.stroke();
      g.strokeStyle = "rgba(255,255,255,0.42)";
      g.lineWidth = 1.3;
      g.beginPath();
      g.moveTo(pocketX + pocketRadius, pocketY + pocketHeight - 1.3);
      g.lineTo(pocketX + pocketWidth - pocketRadius, pocketY + pocketHeight - 1.3);
      g.moveTo(pocketX + pocketWidth - 1.3, pocketY + pocketRadius);
      g.lineTo(pocketX + pocketWidth - 1.3, pocketY + pocketHeight - pocketRadius);
      g.stroke();
      // 포켓 위쪽 가로 그립
      const gripX = pocketX + 4;
      const gripWidth = pocketWidth - 8;
      const gripY = pocketY + 6;
      const gripHeight = 6;
      g.fillStyle = "rgba(70,75,84,0.92)";
      g.fillRect(gripX, gripY, gripWidth, gripHeight);
      g.fillStyle = "rgba(210,214,220,0.6)";
      g.fillRect(gripX, gripY, gripWidth, 1.4);
      g.fillStyle = "rgba(14,16,21,0.6)";
      g.fillRect(gripX, gripY + gripHeight - 1.4, gripWidth, 1.4);
      g.fillStyle = "rgba(10,12,16,0.5)";
      g.fillRect(gripX, gripY + gripHeight, gripWidth, pocketHeight - gripHeight - 11);

      // ④ 눌린 금속 — 한쪽은 그늘, 반대쪽은 반사
      const dent = (cx: number, cy: number, r: number, strength: number) => {
        const angle = random() * Math.PI * 2;
        const dx = Math.cos(angle);
        const dy = Math.sin(angle);
        let gradient = g.createRadialGradient(
          cx + dx * r * 0.4,
          cy + dy * r * 0.4,
          0,
          cx + dx * r * 0.4,
          cy + dy * r * 0.4,
          r,
        );
        gradient.addColorStop(0, `rgba(22,25,31,${(0.24 * strength).toFixed(3)})`);
        gradient.addColorStop(1, "rgba(22,25,31,0)");
        g.fillStyle = gradient;
        g.fillRect(cx - r * 1.6, cy - r * 1.6, r * 3.2, r * 3.2);
        gradient = g.createRadialGradient(
          cx - dx * r * 0.4,
          cy - dy * r * 0.4,
          0,
          cx - dx * r * 0.4,
          cy - dy * r * 0.4,
          r * 0.8,
        );
        gradient.addColorStop(0, `rgba(255,255,255,${(0.2 * strength).toFixed(3)})`);
        gradient.addColorStop(1, "rgba(255,255,255,0)");
        g.fillStyle = gradient;
        g.fillRect(cx - r * 1.6, cy - r * 1.6, r * 3.2, r * 3.2);
      };
      for (let i = 0; i < 3; i++)
        dent(
          panelLeft + 20 + random() * (panelWidth - 40),
          40 + random() * (H - 80),
          15 + random() * 18,
          (0.6 + random() * 0.4) * wear,
        );
      dent(
        panelLeft + panelWidth * (random() < 0.5 ? 0.2 : 0.8),
        H * (0.72 + random() * 0.14),
        26 + random() * 12,
        0.85 * wear,
      );

      // ⑤ 흘러내린 때·녹물 + 번진 자국
      for (let i = 0; i < 10; i++) {
        const x = panelLeft + random() * panelWidth;
        const y0 = random() * H * 0.5;
        const len = 50 + random() * 200;
        const streakWidth = 1 + random() * 2.4;
        const rgb = random() < 0.3 ? "96,60,32" : "40,44,52";
        const gradient = g.createLinearGradient(0, y0, 0, y0 + len);
        gradient.addColorStop(0, `rgba(${rgb},${((0.13 + random() * 0.1) * wear).toFixed(3)})`);
        gradient.addColorStop(1, `rgba(${rgb},0)`);
        g.fillStyle = gradient;
        g.fillRect(x, y0, streakWidth, len);
      }
      for (let i = 0; i < 3; i++) {
        const cx = panelLeft + 20 + random() * (panelWidth - 40);
        const cy = H * (0.55 + random() * 0.36);
        const blotSize = 11 + random() * 18;
        const rgb = random() < 0.5 ? "76,52,30" : "36,40,48";
        g.fillStyle = `rgba(${rgb},${((0.08 + random() * 0.08) * wear).toFixed(3)})`;
        g.beginPath();
        const n = 12;
        for (let j = 0; j <= n; j++) {
          const angle = (j / n) * Math.PI * 2;
          const r = blotSize * (0.5 + random() * 0.9);
          const qx = cx + Math.cos(angle) * r;
          const qy = cy + Math.sin(angle) * r * 1.2;
          if (j === 0) g.moveTo(qx, qy);
          else g.lineTo(qx, qy);
        }
        g.closePath();
        g.fill();
      }

      // ⑥ 기스 — 패널 안 + 손잡이 둘레
      const scratch = (x: number, y: number, scratchLength: number, angle: number, isLight: boolean) => {
        g.strokeStyle = isLight
          ? `rgba(255,255,255,${((0.13 + random() * 0.14) * wear).toFixed(3)})`
          : `rgba(24,27,33,${((0.15 + random() * 0.15) * wear).toFixed(3)})`;
        g.lineWidth = 0.6 + random() * 1.0;
        g.beginPath();
        g.moveTo(x, y);
        g.lineTo(x + Math.cos(angle) * scratchLength, y + Math.sin(angle) * scratchLength);
        g.stroke();
      };
      for (let i = 0; i < 18; i++)
        scratch(
          panelLeft + random() * panelWidth,
          random() * H,
          6 + random() * 26,
          (random() - 0.5) * 1.0 + (random() < 0.5 ? 0 : Math.PI / 2),
          random() < 0.5,
        );
      for (let i = 0; i < 12; i++)
        scratch(
          pocketX + pocketWidth / 2 + (random() - 0.5) * pocketWidth * 3,
          pocketY + pocketHeight / 2 + (random() - 0.5) * pocketHeight * 1.8,
          7 + random() * 20,
          random() * Math.PI * 2,
          random() < 0.55,
        );

      // ⑦ 킥패널 아래로 갈수록 진해지는 때
      const grime = g.createLinearGradient(0, H, 0, kickY - 20);
      grime.addColorStop(0, "rgba(20,22,27,0.4)");
      grime.addColorStop(1, "rgba(20,22,27,0)");
      g.fillStyle = grime;
      g.fillRect(panelLeft, kickY - 20, panelWidth, H - (kickY - 20));

      // ⑧ 미세 알갱이
      for (let i = 0; i < 1100; i++) {
        g.fillStyle = `rgba(34,38,45,${(0.025 + random() * 0.05).toFixed(3)})`;
        g.fillRect(panelLeft + random() * panelWidth, random() * H, 1 + random(), 1 + random());
      }
      drawGrain(g, W, H, seed * 53 + 7, 0.4);

      // ⑨ 양옆 문틀 — 살짝 어둡게 해 밝은 문 면을 좁아 보이게 한다
      g.fillStyle = `rgba(${hexToRgb(frameColor)},0.82)`;
      g.fillRect(0, 0, jambWidth, H);
      g.fillRect(panelRight, 0, jambWidth, H);

      // 딱딱한 검정 테두리 대신 네 변을 은은하게 어둡게 — 문이 프레임에 잠긴 듯 보인다.
      // 외곽선은 메시의 조절 가능한 한 줄이 맡는다.
      const edge = 22;
      const edgeShade = (
        x: number,
        y: number,
        w: number,
        h: number,
        x0: number,
        y0: number,
        x1: number,
        y1: number,
      ) => {
        const gradient = g.createLinearGradient(x0, y0, x1, y1);
        gradient.addColorStop(0, "rgba(8,10,14,0.42)");
        gradient.addColorStop(1, "rgba(8,10,14,0)");
        g.fillStyle = gradient;
        g.fillRect(x, y, w, h);
      };
      edgeShade(0, 0, W, edge, 0, 0, 0, edge); // 위
      edgeShade(0, H - edge, W, edge, 0, H, 0, H - edge); // 아래
      edgeShade(0, 0, edge, H, 0, 0, edge, 0); // 왼쪽
      edgeShade(W - edge, 0, edge, H, W, 0, W - edge, 0); // 오른쪽
    },
    { width: DOOR_TEXTURE_WIDTH, height: DOOR_TEXTURE_HEIGHT },
  );
}

/** 문 밑 발판의 때·잔기스. 차체색을 바탕에 굽고 흰/검 얼룩을 옅게 얹는다(재질 color 는 흰색). */
export function makeTrainStepTexture(seed = 7, color = "#1b2029"): THREE.CanvasTexture {
  return makeCachedCanvasTexture(
    `trainStep|${seed}:${color}`,
    (g, W, H) => {
      const random = createRandom(seed * 91 + 7);
      g.fillStyle = color;
      g.fillRect(0, 0, W, H);
      for (let i = 0; i < 11; i++) {
        const cx = random() * W;
        const cy = random() * H;
        const r = 18 + random() * 46;
        const tone = random() < 0.5 ? "255,255,255" : "18,20,26";
        const gradient = g.createRadialGradient(cx, cy, 0, cx, cy, r);
        gradient.addColorStop(0, `rgba(${tone},${(0.04 + random() * 0.07).toFixed(3)})`);
        gradient.addColorStop(1, `rgba(${tone},0)`);
        g.fillStyle = gradient;
        g.fillRect(cx - r, cy - r, r * 2, r * 2);
      }
      // 밟는 면이라 긁힌 자국이 자연스럽다
      for (let i = 0; i < 7; i++) {
        g.strokeStyle = `rgba(16,18,24,${(0.1 + random() * 0.16).toFixed(3)})`;
        g.lineWidth = 0.6 + random() * 1.0;
        const x0 = random() * W;
        const y0 = random() * H;
        g.beginPath();
        g.moveTo(x0, y0);
        g.lineTo(x0 + (random() - 0.5) * 46, y0 + (random() - 0.5) * 12);
        g.stroke();
      }
    },
    { width: 128, willReadFrequently: false },
  );
}

function hexToRgb(hex: string): string {
  const n = parseInt(hex.slice(1), 16);
  return `${(n >> 16) & 255},${(n >> 8) & 255},${n & 255}`;
}

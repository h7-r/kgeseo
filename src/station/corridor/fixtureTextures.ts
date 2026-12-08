/** 복도 설비의 낡은 면 텍스처 — 형광등 확산판·문짝. */
import { createRandom } from "@/engine/random";
import { makeCachedCanvasTexture } from "@/engine/textures/canvas";

/**
 * 형광등 확산판(우유빛 아크릴). 얼룩과 죽은 벌레 자국이 낡음을 가장 빨리 말해 준다.
 * planeGeometry(폭, 길이) 의 UV 세로가 긴 쪽이라 캔버스도 세로로 길어야 한다 — 가로로 그리면 얼룩이 나뭇결처럼 늘어난다.
 */
export function makeFluorescentPanelTexture(seed = 1, grime = 1) {
  return makeCachedCanvasTexture(
    `fluorescentPanel|${seed}|${grime.toFixed(2)}`,
    (g, W, H) => {
      const random = createRandom(seed * 977 + 13);
      const scaleAlpha = (v: number) => Math.min(0.85, v * grime);

      // 바탕은 밝아야 한다. 등은 주변보다 밝아서 등으로 읽힌다.
      g.fillStyle = "#f2f0e7";
      g.fillRect(0, 0, W, H);

      // 형광등 관 2줄 — 관 자리만 더 밝고 사이는 살짝 어둡다
      for (const cx of [W * 0.3, W * 0.7]) {
        const gradient = g.createLinearGradient(cx - W * 0.22, 0, cx + W * 0.22, 0);
        gradient.addColorStop(0, "rgba(255,255,255,0)");
        gradient.addColorStop(0.5, "rgba(255,255,255,0.95)");
        gradient.addColorStop(1, "rgba(255,255,255,0)");
        g.fillStyle = gradient;
        g.fillRect(cx - W * 0.22, 8, W * 0.44, H - 16);
      }
      // 관 양 끝 소켓 자국
      for (const cx of [W * 0.3, W * 0.7])
        for (const cy of [16, H - 16]) {
          g.fillStyle = `rgba(70,66,58,${scaleAlpha(0.5)})`;
          g.fillRect(cx - 13, cy - 7, 26, 14);
        }

      // 누런 얼룩 — 군데군데만. 판 전체를 덮으면 나무가 된다.
      for (let i = 0; i < 30; i++) {
        const cx = random() * W;
        const cy = random() * H;
        const r = 14 + random() * 70;
        const gradient = g.createRadialGradient(cx, cy, 0, cx, cy, r);
        gradient.addColorStop(0, `rgba(122,112,88,${scaleAlpha(0.07 + random() * 0.1)})`);
        gradient.addColorStop(1, "rgba(122,112,88,0)");
        g.fillStyle = gradient;
        g.fillRect(cx - r, cy - r, r * 2, r * 2);
      }

      // 물 샌 자국
      for (let i = 0; i < 5; i++) {
        const cx = random() * W;
        const cy = random() * H;
        const rx = 16 + random() * 40;
        const ry = rx * (0.7 + random() * 0.5);
        g.strokeStyle = `rgba(96,84,56,${scaleAlpha(0.26)})`;
        g.lineWidth = 2.5;
        g.beginPath();
        g.ellipse(cx, cy, rx, ry, random() * Math.PI, 0, Math.PI * 2);
        g.stroke();
      }

      // 튄 자국 — 덩어리만 있으면 점이고, 주변 방울이 붙어야 튄 것으로 읽힌다
      const splatter = (cx: number, cy: number, size: number) => {
        g.beginPath();
        const n = 11;
        for (let i = 0; i <= n; i++) {
          const angle = (i / n) * Math.PI * 2;
          const r = size * (0.5 + random() * 0.9);
          const px = cx + Math.cos(angle) * r;
          const py = cy + Math.sin(angle) * r * 1.2;
          if (i === 0) g.moveTo(px, py);
          else g.lineTo(px, py);
        }
        g.closePath();
        g.fill();
        for (let k = 0; k < 12; k++) {
          const angle = random() * Math.PI * 2;
          const d = size * (1.1 + random() * 2.8);
          const dropletRadius = size * (0.05 + random() * 0.2);
          g.beginPath();
          g.ellipse(
            cx + Math.cos(angle) * d,
            cy + Math.sin(angle) * d * 1.3,
            dropletRadius,
            dropletRadius * (0.6 + random() * 0.9),
            random() * Math.PI,
            0,
            Math.PI * 2,
          );
          g.fill();
        }
      };
      for (let i = 0; i < 18; i++) {
        const brown = random() < 0.5 ? "72,58,36" : "54,48,40";
        g.fillStyle = `rgba(${brown},${scaleAlpha(0.22 + random() * 0.3)})`;
        splatter(10 + random() * (W - 20), 20 + random() * (H - 40), 3 + random() * 9);
      }

      // 흘러내린 자국
      for (let i = 0; i < 13; i++) {
        const x = 12 + random() * (W - 24);
        const y0 = 20 + random() * (H - 140);
        const len = 30 + random() * 90;
        const streakWidth = 1.5 + random() * 3.5;
        const gradient = g.createLinearGradient(0, y0, 0, y0 + len);
        gradient.addColorStop(0, `rgba(70,58,38,${scaleAlpha(0.3)})`);
        gradient.addColorStop(1, "rgba(70,58,38,0)");
        g.fillStyle = gradient;
        g.fillRect(x, y0, streakWidth, len);
        g.fillStyle = `rgba(70,58,38,${scaleAlpha(0.28)})`;
        g.beginPath();
        g.ellipse(x + streakWidth / 2, y0 + len, streakWidth * 1.4, streakWidth * 1.9, 0, 0, Math.PI * 2);
        g.fill();
      }

      // 쌓인 먼지 — 경계가 울퉁불퉁해야 테두리 칠이 아니라 쌓인 것이 된다
      const dustBank = (axis: "horizontal" | "vertical", direction: number, thickness: number) => {
        g.fillStyle = `rgba(58,52,40,${scaleAlpha(0.3)})`;
        g.beginPath();
        if (axis === "horizontal") {
          const y0 = direction > 0 ? 0 : H;
          g.moveTo(0, y0);
          for (let x = 0; x <= W; x += 8) {
            const d = thickness * (0.45 + 0.55 * random());
            g.lineTo(x, y0 + direction * d);
          }
          g.lineTo(W, y0);
        } else {
          const x0 = direction > 0 ? 0 : W;
          g.moveTo(x0, 0);
          for (let y = 0; y <= H; y += 10) {
            const d = thickness * (0.45 + 0.55 * random());
            g.lineTo(x0 + direction * d, y);
          }
          g.lineTo(x0, H);
        }
        g.closePath();
        g.fill();
      };
      dustBank("horizontal", 1, 26);
      dustBank("horizontal", -1, 30);
      dustBank("vertical", 1, 22);
      dustBank("vertical", -1, 22);
      for (const [cx, cy] of [
        [0, 0],
        [W, 0],
        [0, H],
        [W, H],
      ]) {
        const gradient = g.createRadialGradient(cx, cy, 0, cx, cy, 70);
        gradient.addColorStop(0, `rgba(48,42,32,${scaleAlpha(0.42)})`);
        gradient.addColorStop(1, "rgba(48,42,32,0)");
        g.fillStyle = gradient;
        g.fillRect(cx - 70, cy - 70, 140, 140);
      }

      // 죽은 벌레 — 트로프 골인 좌우 가장자리에 몰린다
      for (let i = 0; i < 62; i++) {
        const towardEdge = Math.pow(random(), 0.5);
        const x = random() < 0.5 ? 6 + (1 - towardEdge) * (W * 0.45) : W - 6 - (1 - towardEdge) * (W * 0.45);
        const y = 14 + random() * (H - 28);
        const r = 1.6 + random() * (random() < 0.15 ? 5.5 : 2.8);
        g.fillStyle = `rgba(34,29,22,${scaleAlpha(0.55 + random() * 0.4)})`;
        g.beginPath();
        g.ellipse(x, y, r * (0.4 + random() * 0.5), r, random() * Math.PI, 0, Math.PI * 2);
        g.fill();
        if (r > 3.2) {
          g.strokeStyle = `rgba(34,29,22,${scaleAlpha(0.5)})`;
          g.lineWidth = 1;
          for (let k = 0; k < 3; k++) {
            const angle = random() * Math.PI * 2;
            g.beginPath();
            g.moveTo(x, y);
            g.lineTo(x + Math.cos(angle) * r * 1.8, y + Math.sin(angle) * r * 2.2);
            g.stroke();
          }
        }
      }

      // 거미줄 — 네 모서리에만 옅게
      g.strokeStyle = `rgba(150,146,134,${scaleAlpha(0.4)})`;
      g.lineWidth = 1;
      for (const [cx, cy] of [
        [6, 6],
        [W - 6, 6],
        [6, H - 6],
        [W - 6, H - 6],
      ])
        for (let k = 1; k <= 3; k++) {
          g.beginPath();
          g.arc(cx, cy, 10 + k * 9, 0, Math.PI * 2);
          g.stroke();
        }

      // 테두리 때 — 틀에 닿는 가장자리만
      const rim = (x0: number, y0: number, w: number, h: number, a: number) => {
        g.fillStyle = `rgba(40,35,27,${scaleAlpha(a)})`;
        g.fillRect(x0, y0, w, h);
      };
      for (let i = 0; i < 10; i++) {
        rim(0, 0, W, 2 + random() * 7, 0.12 + random() * 0.14);
        rim(0, H - (2 + random() * 7), W, 9, 0.12 + random() * 0.14);
        rim(0, 0, 2 + random() * 6, H, 0.1 + random() * 0.12);
        rim(W - (2 + random() * 6), 0, 8, H, 0.1 + random() * 0.12);
      }

      // 미세 점 — 밝기를 깎지 않을 만큼만
      for (let i = 0; i < 1500; i++) {
        g.fillStyle = `rgba(60,55,45,${scaleAlpha(0.04 + random() * 0.08)})`;
        g.fillRect(random() * W, random() * H, 1 + random(), 1 + random());
      }

      // 먼지 뭉치 — 흐린 큰 얼룩 안에 진한 심을 넣어야 덩어리로 보인다
      for (let i = 0; i < 14; i++) {
        const cx = random() * W;
        const cy = random() * H;
        const r = 8 + random() * 26;
        const gradient = g.createRadialGradient(cx, cy, 0, cx, cy, r);
        gradient.addColorStop(0, `rgba(52,47,38,${scaleAlpha(0.3 + random() * 0.2)})`);
        gradient.addColorStop(0.6, `rgba(52,47,38,${scaleAlpha(0.14)})`);
        gradient.addColorStop(1, "rgba(52,47,38,0)");
        g.fillStyle = gradient;
        g.fillRect(cx - r, cy - r, r * 2, r * 2);
        g.fillStyle = `rgba(40,36,29,${scaleAlpha(0.35)})`;
        g.beginPath();
        g.ellipse(
          cx + (random() - 0.5) * r * 0.5,
          cy + (random() - 0.5) * r * 0.5,
          r * 0.22,
          r * 0.16,
          random() * Math.PI,
          0,
          Math.PI * 2,
        );
        g.fill();
      }

      // 툰 테두리선 — 외곽선은 실루엣 바깥만 두르므로 판과 틀이 만나는 안쪽 경계는 여기서 긋는다
      g.strokeStyle = "rgba(19,19,20,0.85)";
      g.lineWidth = 7;
      g.strokeRect(3.5, 3.5, W - 7, H - 7);
      g.strokeStyle = "rgba(19,19,20,0.35)";
      g.lineWidth = 2;
      g.strokeRect(11, 11, W - 22, H - 22);
    },
    { width: 160, height: 640 },
  );
}

/**
 * 낡은 문짝. 낡음은 어둡게가 아니라 얼룩덜룩하게다 — 균일하게 어두우면 새 문을 어두운 데 둔 것으로 보인다.
 * 캔버스는 문 비율(폭 3 : 높이 6.4)에 맞춘 세로로 긴 256×544.
 */
export function makeWornDoorTexture(seed = 1, grime = 1) {
  return makeCachedCanvasTexture(
    `wornDoor|${seed}|${grime.toFixed(2)}`,
    (g, W, H) => {
      const random = createRandom(seed * 613 + 29);
      const scaleAlpha = (v: number) => Math.min(0.92, v * grime);

      g.fillStyle = "#9b968b";
      g.fillRect(0, 0, W, H);

      // 넓게 겹친 색 얼룩 — 세월의 바탕
      for (let i = 0; i < 46; i++) {
        const cx = random() * W;
        const cy = random() * H;
        const r = 20 + random() * 120;
        const tone = random() < 0.5 ? "76,72,64" : "150,146,136";
        const gradient = g.createRadialGradient(cx, cy, 0, cx, cy, r);
        gradient.addColorStop(0, `rgba(${tone},${scaleAlpha(0.08 + random() * 0.16)})`);
        gradient.addColorStop(1, `rgba(${tone},0)`);
        g.fillStyle = gradient;
        g.fillRect(cx - r, cy - r, r * 2, r * 2);
      }

      // 페인트 벗겨짐 — 테두리 한 줄이 있어야 얼룩이 아니라 떨어져 나간 단차로 보인다
      const peel = (cx: number, cy: number, size: number) => {
        g.beginPath();
        const n = 9 + Math.floor(random() * 6);
        for (let i = 0; i <= n; i++) {
          const angle = (i / n) * Math.PI * 2;
          const r = size * (0.35 + random() * 0.95);
          const px = cx + Math.cos(angle) * r;
          const py = cy + Math.sin(angle) * r * 1.3;
          if (i === 0) g.moveTo(px, py);
          else g.lineTo(px, py);
        }
        g.closePath();
        g.fillStyle = `rgba(96,88,74,${scaleAlpha(0.55)})`;
        g.fill();
        g.strokeStyle = `rgba(52,47,39,${scaleAlpha(0.6)})`;
        g.lineWidth = 1.6;
        g.stroke();
      };
      for (let i = 0; i < 26; i++) {
        // 발에 차이고 물이 닿는 아래쪽이 더 벗겨진다
        const towardBottom = Math.pow(random(), 0.6);
        peel(6 + random() * (W - 12), 20 + towardBottom * (H - 30), 4 + random() * 16);
      }

      // 녹물·빗물 흘러내린 자국
      for (let i = 0; i < 22; i++) {
        const x = random() * W;
        const y0 = random() * H * 0.55;
        const len = 60 + random() * 260;
        const streakWidth = 1 + random() * 4;
        const rust = random() < 0.45 ? "104,66,34" : "62,58,48";
        const gradient = g.createLinearGradient(0, y0, 0, y0 + len);
        gradient.addColorStop(0, `rgba(${rust},${scaleAlpha(0.32)})`);
        gradient.addColorStop(1, `rgba(${rust},0)`);
        g.fillStyle = gradient;
        g.fillRect(x, y0, streakWidth, len);
      }

      // 물 차오른 자국 — 문 아랫부분이 젖었다 마른 흔적
      for (let k = 0; k < 3; k++) {
        const base = H - 40 - k * 34 - random() * 20;
        g.beginPath();
        g.moveTo(0, H);
        g.lineTo(0, base);
        for (let x = 0; x <= W; x += 7) g.lineTo(x, base + (random() - 0.5) * 12);
        g.lineTo(W, H);
        g.closePath();
        g.fillStyle = `rgba(70,60,44,${scaleAlpha(0.16)})`;
        g.fill();
      }

      // 아래쪽 때
      const bottomGrime = g.createLinearGradient(0, H, 0, H * 0.6);
      bottomGrime.addColorStop(0, `rgba(38,34,27,${scaleAlpha(0.55)})`);
      bottomGrime.addColorStop(1, "rgba(38,34,27,0)");
      g.fillStyle = bottomGrime;
      g.fillRect(0, H * 0.6, W, H * 0.4);

      // 긁힘 — 어두운 얼룩만 있으면 평평해 보인다
      for (let i = 0; i < 40; i++) {
        const x = random() * W;
        const y = random() * H;
        const angle = (random() - 0.5) * 0.8 + (random() < 0.5 ? 0 : Math.PI / 2);
        const scratchLength = 6 + random() * 40;
        g.strokeStyle = random() < 0.5 ? `rgba(190,186,176,${scaleAlpha(0.25)})` : `rgba(46,42,35,${scaleAlpha(0.3)})`;
        g.lineWidth = 0.8 + random() * 1.4;
        g.beginPath();
        g.moveTo(x, y);
        g.lineTo(x + Math.cos(angle) * scratchLength, y + Math.sin(angle) * scratchLength);
        g.stroke();
      }

      // 튄 자국
      for (let i = 0; i < 10; i++) {
        g.fillStyle = `rgba(58,50,36,${scaleAlpha(0.3)})`;
        const cx = random() * W;
        const cy = random() * H;
        const size = 2 + random() * 7;
        g.beginPath();
        const n = 10;
        for (let j = 0; j <= n; j++) {
          const angle = (j / n) * Math.PI * 2;
          const r = size * (0.5 + random() * 0.9);
          const px = cx + Math.cos(angle) * r;
          const py = cy + Math.sin(angle) * r;
          if (j === 0) g.moveTo(px, py);
          else g.lineTo(px, py);
        }
        g.closePath();
        g.fill();
        for (let m = 0; m < 8; m++) {
          const angle = random() * Math.PI * 2;
          const d = size * (1.2 + random() * 2.4);
          const dropletRadius = size * 0.12;
          g.beginPath();
          g.arc(cx + Math.cos(angle) * d, cy + Math.sin(angle) * d, dropletRadius, 0, Math.PI * 2);
          g.fill();
        }
      }

      for (let i = 0; i < 2200; i++) {
        g.fillStyle = `rgba(50,46,38,${scaleAlpha(0.05 + random() * 0.1)})`;
        g.fillRect(random() * W, random() * H, 1 + random(), 1 + random());
      }

      // 툰 테두리
      g.strokeStyle = "rgba(19,19,20,0.8)";
      g.lineWidth = 8;
      g.strokeRect(4, 4, W - 8, H - 8);
    },
    { width: 256, height: 544 },
  );
}

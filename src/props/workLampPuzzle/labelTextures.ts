// 글자는 폴리곤으로 깎지 않고 캔버스에 그린다 — 비싸기만 하고 안 예쁘다(벽함 라벨과 같은 원칙).
import { createRandom } from "@/engine/random";
import { makeCachedCanvasTexture, SIGN_FONT } from "@/engine/textures/canvas";
import { CORRIDOR_INK_COLOR } from "@/station/corridor/corridorLighting";

/** 분기함에 붙은 작은 명판 — 「A-1 / 조명분기」 */
export function makeJunctionLabelTexture(text = "A-1", background = "#aeb6bd", ink = CORRIDOR_INK_COLOR, wear = 1) {
  return makeCachedCanvasTexture(
    `workLampJunctionLabel|${text}|${background}|${ink}|${wear}`,
    (g, W, H) => {
      g.fillStyle = background;
      g.fillRect(0, 0, W, H);
      // 툰 테두리를 그림 안에 그린다 — 주변 외곽선과 굵기가 맞아야 한다
      g.strokeStyle = ink;
      g.lineWidth = 9;
      g.strokeRect(4.5, 4.5, W - 9, H - 9);
      g.fillStyle = ink;
      g.textAlign = "center";
      g.textBaseline = "middle";
      g.font = `bold 62px ${SIGN_FONT}`;
      g.fillText(text, W / 2, H * 0.38);
      g.font = `26px ${SIGN_FONT}`;
      g.fillText("조명분기", W / 2, H * 0.76);
      // 낡음 — 새 표지판은 이 세계에 없다
      const random = createRandom(text.charCodeAt(0) * 31 + 7);
      g.globalAlpha = 0.25 * wear;
      for (let i = 0; i < 26 * wear; i++) {
        g.fillStyle = random() > 0.5 ? "#2b2a25" : "#efe6c8";
        const x = random() * W,
          y = random() * H,
          w = 2 + random() * 26,
          h = 1 + random() * 4;
        g.fillRect(x, y, w, h);
      }
      g.globalAlpha = 1;
    },
    { width: 256, height: 128, willReadFrequently: false, anisotropy: 4 },
  );
}

/** 비상문 해제 버튼 명판. 붉은 버튼만 두면 정체를 모른다 — 실물 개방 버튼도 반드시 명판이 있다. */
export function makeReleaseLabelTexture(background = "#b5443a", ink = "#f4f6f8", wear = 1) {
  return makeCachedCanvasTexture(
    `workLampReleaseLabel|${background}|${ink}|${wear}`,
    (g, W, H) => {
      g.fillStyle = background;
      g.fillRect(0, 0, W, H);
      g.strokeStyle = CORRIDOR_INK_COLOR;
      g.lineWidth = 7;
      g.strokeRect(3.5, 3.5, W - 7, H - 7);
      g.fillStyle = ink;
      g.textAlign = "center";
      g.textBaseline = "middle";
      g.font = `bold 46px ${SIGN_FONT}`;
      g.fillText("비상문 개방", W / 2, H * 0.44);
      g.font = `22px ${SIGN_FONT}`;
      g.fillText("EMERGENCY DOOR RELEASE", W / 2, H * 0.79);
      const random = createRandom(41);
      g.globalAlpha = 0.22 * wear;
      for (let i = 0; i < 20 * wear; i++) {
        g.fillStyle = random() > 0.5 ? "#2b2a25" : "#efe6c8";
        g.fillRect(random() * W, random() * H, 2 + random() * 18, 1 + random() * 3);
      }
      g.globalAlpha = 1;
    },
    { width: 256, height: 96, willReadFrequently: false, anisotropy: 4 },
  );
}

const CIRCUIT_NAMES = ["조명", "동력", "예비", "본선", "접지", "예비"];

/** 차단기함 속 회로 표찰 — 칸마다 무슨 회로인지 적힌 흰 띠 */
export function makeCircuitStripTexture(wear = 1) {
  return makeCachedCanvasTexture(
    `workLampCircuitStrip|${wear}`,
    (g, W, H) => {
      g.fillStyle = "#d8dce0";
      g.fillRect(0, 0, W, H);
      g.strokeStyle = "#2a2d31";
      g.lineWidth = 2;
      g.fillStyle = "#1b1d21";
      // 실물 명판 글씨는 띠 높이의 절반쯤이다. 꽉 채우면 표지판이 된다.
      g.font = `bold 20px ${SIGN_FONT}`;
      g.textBaseline = "middle";
      const n = CIRCUIT_NAMES.length;
      for (let i = 0; i < n; i++) {
        const x = (W / n) * i;
        g.strokeRect(x + 1, 1, W / n - 2, H - 2);
        g.textAlign = "center";
        g.fillText(CIRCUIT_NAMES[i], x + W / n / 2, H / 2 + 1);
      }
      const random = createRandom(77);
      g.globalAlpha = 0.2 * wear;
      for (let i = 0; i < 16 * wear; i++) {
        g.fillStyle = "#4a443a";
        g.fillRect(random() * W, random() * H, 2 + random() * 14, 1 + random() * 2);
      }
      g.globalAlpha = 1;
    },
    { width: 512, height: 44, willReadFrequently: false, anisotropy: 4 },
  );
}

/**
 * 분필 자국 — 글자와 「몇 번째 칸」을 같이 적는다. 읽은 순서대로 넣으면 되는 건 퍼즐이 아니다.
 * 바탕은 투명 — 판을 덧댄 게 아니라 벽에 그려진 것으로 보여야 한다.
 */
export function makeChalkMarkTexture(order = 1, glyph = "V", color = "#dfe6ea", seed = 3) {
  return makeCachedCanvasTexture(
    `workLampChalk|${order}|${glyph}|${color}|${seed}`,
    (g, W, H) => {
      const random = createRandom(seed * 977 + order);
      // 조금씩 어긋나게 여러 번 겹쳐 그어야 손으로 그은 티가 난다(한 번이면 폰트를 찍은 것 같다).
      const overdraw = (draw: () => void, times = 3) => {
        for (let i = 0; i < times; i++) {
          g.save();
          g.translate((random() - 0.5) * 3.2, (random() - 0.5) * 3.2);
          g.rotate((random() - 0.5) * 0.012);
          g.globalAlpha = 0.34 + random() * 0.3;
          draw();
          g.restore();
        }
      };

      g.strokeStyle = color;
      g.fillStyle = color;
      g.lineCap = "round";
      g.lineJoin = "round";

      overdraw(() => {
        g.font = `bold 150px ${SIGN_FONT}`;
        g.textAlign = "center";
        g.textBaseline = "middle";
        g.fillText(glyph, W / 2, H * 0.44);
      }, 4);

      overdraw(() => {
        g.lineWidth = 5;
        g.strokeRect(W / 2 - 34, H * 0.7 - 26, 68, 52);
        g.font = `bold 44px ${SIGN_FONT}`;
        g.textAlign = "center";
        g.textBaseline = "middle";
        g.fillText(String(order), W / 2, H * 0.7);
      }, 3);

      // 분필 가루 — 이게 있어야 '그은 것'으로 보인다
      g.globalAlpha = 1;
      for (let i = 0; i < 150; i++) {
        const a = random() * Math.PI * 2;
        const r = 50 + random() * 90;
        g.globalAlpha = 0.05 + random() * 0.16;
        g.fillRect(W / 2 + Math.cos(a) * r, H * 0.5 + Math.sin(a) * r, 1 + random() * 2, 1 + random() * 2);
      }
      g.globalAlpha = 1;
    },
    { width: 256, willReadFrequently: false, anisotropy: 4 },
  );
}

const HANDWRITING_COLOR = "#e9e2cf";

/**
 * 누가 매직으로 휘갈긴 한 단어(나눔손글씨 엉겅퀴). 할 일을 다 적으면 퍼즐이 설명서가 된다.
 * 캔버스는 글꼴이 다 받아진 뒤에 그려야 손글씨가 된다 — 대체 글꼴로 먼저 그리고 받아지면 다시 그린다.
 */
export function makeHandwritingTexture(text: string) {
  const draw = (g: CanvasRenderingContext2D, W: number, H: number) => {
    g.clearRect(0, 0, W, H);
    const random = createRandom(text.length * 131 + text.charCodeAt(0));
    g.save();
    g.translate(W / 2, H / 2);
    g.rotate(-0.06);
    g.fillStyle = HANDWRITING_COLOR;
    g.textAlign = "center";
    g.textBaseline = "middle";
    g.font = `170px "Eonggeongkwi", ${SIGN_FONT}`;
    // 두 번 겹쳐 쓴다 — 매직이 한 번에 고르게 안 나온 자국
    for (let i = 0; i < 2; i++) {
      g.globalAlpha = i ? 0.45 : 0.9;
      g.fillText(text, (random() - 0.5) * 4, (random() - 0.5) * 4);
    }
    g.globalAlpha = 0.7;
    g.strokeStyle = HANDWRITING_COLOR;
    g.lineWidth = 6;
    g.lineCap = "round";
    g.beginPath();
    g.moveTo(-text.length * 60, 78);
    g.quadraticCurveTo(0, 92, text.length * 64, 70);
    g.stroke();
    g.restore();
  };
  return makeCachedCanvasTexture(`workLampHandwriting|${text}`, draw, {
    width: 512,
    height: 256,
    willReadFrequently: false,
    anisotropy: 4,
    onCreate: (texture, canvas) => {
      if (typeof document === "undefined" || !document.fonts?.load) return;
      document.fonts
        .load(`170px "Eonggeongkwi"`, text)
        .then(() => {
          const g = canvas.getContext("2d");
          if (!g) return;
          draw(g, canvas.width, canvas.height);
          texture.needsUpdate = true;
        })
        .catch(() => {});
    },
  });
}

/** 액자 아래 놋쇠 명판 */
export function makeNameplateTexture(title: string, subtitle: string, background = "#b89b52") {
  return makeCachedCanvasTexture(
    `workLampNameplate|${title}|${subtitle}|${background}`,
    (g, W, H) => {
      const gradient = g.createLinearGradient(0, 0, 0, H);
      gradient.addColorStop(0, background);
      gradient.addColorStop(0.5, "#ffffff22");
      gradient.addColorStop(1, background);
      g.fillStyle = background;
      g.fillRect(0, 0, W, H);
      g.fillStyle = gradient;
      g.fillRect(0, 0, W, H);
      g.strokeStyle = "#2a2418";
      g.lineWidth = 6;
      g.strokeRect(4, 4, W - 8, H - 8);
      g.strokeStyle = "rgba(42,36,24,0.5)";
      g.lineWidth = 2;
      g.strokeRect(14, 14, W - 28, H - 28);
      g.fillStyle = "#1e1a12";
      g.textAlign = "center";
      g.textBaseline = "middle";
      g.font = `bold 50px ${SIGN_FONT}`;
      g.fillText(title, W / 2, H * 0.4);
      g.font = `24px ${SIGN_FONT}`;
      g.fillText(subtitle, W / 2, H * 0.76);
    },
    { width: 512, height: 128, willReadFrequently: false, anisotropy: 4 },
  );
}

/** 줄 나누기 — 한글은 글자 단위로 끊어도 읽히지만 낱말이 잘리지 않게 띄어쓰기에서 먼저 끊는다 */
function wrapLines(g: CanvasRenderingContext2D, text: string, maxWidth: number) {
  const lines: string[] = [];
  let line = "";
  for (const word of text.split(" ")) {
    const next = line ? `${line} ${word}` : word;
    if (g.measureText(next).width > maxWidth && line) {
      lines.push(line);
      line = word;
    } else line = next;
  }
  if (line) lines.push(line);
  return lines;
}

interface PlaqueText {
  title: string;
  subtitle: string;
  body: string;
  hint: string;
}

/** 그림 아래 긴 황동 명판 — 제목 · 부제 · 설명 · 맨 아래 힌트 문장 */
export function makeLongPlaqueTexture({ title, subtitle, body, hint }: PlaqueText) {
  return makeCachedCanvasTexture(
    `workLampPlaque|${title}|${body}|${hint}`,
    (g, W, H) => {
      const metal = g.createLinearGradient(0, 0, W, H);
      metal.addColorStop(0, "#b89b52");
      metal.addColorStop(0.5, "#cdb16a");
      metal.addColorStop(1, "#a88c48");
      g.fillStyle = metal;
      g.fillRect(0, 0, W, H);
      g.strokeStyle = "#2a2418";
      g.lineWidth = 8;
      g.strokeRect(5, 5, W - 10, H - 10);
      g.strokeStyle = "rgba(42,36,24,0.5)";
      g.lineWidth = 2;
      g.strokeRect(20, 20, W - 40, H - 40);
      g.fillStyle = "#1e1a12";
      g.textAlign = "center";
      g.textBaseline = "middle";
      g.font = `bold 82px ${SIGN_FONT}`;
      g.fillText(title, W / 2, 78);
      g.font = `32px ${SIGN_FONT}`;
      g.fillText(subtitle, W / 2, 138);
      g.fillRect(W * 0.3, 168, W * 0.4, 2);
      g.font = `38px ${SIGN_FONT}`;
      const lines = wrapLines(g, body, W - 130);
      lines.forEach((line, i) => g.fillText(line, W / 2, 212 + i * 52));
      const hintY = 212 + lines.length * 52 + 24;
      g.fillRect(W * 0.12, hintY - 36, W * 0.76, 1.5);
      g.font = `bold 40px ${SIGN_FONT}`;
      g.fillText(hint, W / 2, hintY + 6);
    },
    { width: 1280, height: 512, willReadFrequently: false, anisotropy: 4 },
  );
}

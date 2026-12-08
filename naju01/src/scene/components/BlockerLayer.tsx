import type { ReactNode } from "react";

import { TOON_GRADIENT } from "@/engine/toon";

import type { PresentedControls } from "../../app/presentation";
import { MESH_NAMES } from "../../plan/meshNames";
import { planPoint, UNITS_PER_METER } from "../../plan/sitePlan";
import { computeCollapseTransform } from "../../story/blockerCollapse";
import type { CollapseState } from "../useBlockerCollapse";
import type { BlockerShapes } from "../useBlockerShapes";
import type { GroundShading } from "../useNajuControls";
import type { Terrain } from "../useTerrainLayers";
import GroundMaterial from "./GroundMaterial";

const U = UNITS_PER_METER;

interface BlockerLayerProps {
  controls: PresentedControls;
  blockers: Terrain["blockers"];
  blockerShapes: BlockerShapes;
  clearedBlockers: Set<string>;
  collapse: CollapseState | null;
  shading: GroundShading;
  shade: (color: string) => string;
  outline: ReactNode;
}

/** 높이 있는 구역의 옆구리 바위와 시야 차단물(무너지는 중이면 그 모양으로). */
export default function BlockerLayer({
  controls,
  blockers,
  blockerShapes,
  clearedBlockers,
  collapse,
  shading,
  shade,
  outline,
}: BlockerLayerProps) {
  return (
    <>
      {/* 높이 있는 구역의 옆구리 — 절벽·차단물과 같은 바위 */}
      {blockerShapes?.zoneRocks.map((zoneRock) => (
        <mesh
          name={MESH_NAMES.zoneSides}
          key={`zoneRock-${zoneRock.code}`}
          geometry={zoneRock.geometry}
          receiveShadow
          castShadow
        >
          <GroundMaterial
            shading={shading}
            brightness={controls.brightness}
            doubleSided
            grain
            grainEnabled={controls.groundGrain > 0}
          />
        </mesh>
      ))}

      {/* 시야 차단물 — 끄면 회색 상자 */}
      {blockerShapes
        ? blockerShapes.pieces.map((piece) => {
            // 판정은 무너짐이 끝나는 순간에만 열리므로 「보이는데 못 지나감」이 안 생긴다.
            const isCleared = clearedBlockers.has(piece.code);
            const progress = collapse?.code === piece.code ? collapse.progress : isCleared ? 1 : 0;
            if (isCleared && progress >= 1) return null;
            const transform = computeCollapseTransform(progress, piece.actualHeight ?? 4);
            return (
              <group
                key={`blocker-${piece.code}`}
                position={[0, transform.sink, 0]}
                scale={[1, transform.squash, 1]}
                rotation={[transform.tilt, 0, transform.tilt * 0.4]}
              >
                <mesh name={MESH_NAMES.blockerRock} geometry={piece.rock} receiveShadow castShadow>
                  <GroundMaterial shading={shading} brightness={controls.brightness} doubleSided />
                </mesh>
              </group>
            );
          })
        : blockers.map((blocker) => {
            const w = blocker.x[1] - blocker.x[0];
            const d = blocker.z[1] - blocker.z[0];
            const cx = (blocker.x[0] + blocker.x[1]) / 2;
            const cz = (blocker.z[0] + blocker.z[1]) / 2;
            const foot = blocker.foot ?? 0;
            const floor = blocker.floor ?? 0;
            return (
              <group key={blocker.code}>
                {floor > foot && (
                  <mesh position={planPoint(cx, cz, (foot + floor) / 2)} castShadow receiveShadow>
                    <boxGeometry args={[w * U, (floor - foot) * U, d * U]} />
                    <meshToonMaterial color={shade(controls.cliffColor)} gradientMap={TOON_GRADIENT} />
                    {outline}
                  </mesh>
                )}
                <mesh position={planPoint(cx, cz, floor + blocker.height / 2)} castShadow receiveShadow>
                  <boxGeometry args={[w * U, blocker.height * U, d * U]} />
                  <meshToonMaterial color={shade(controls.blockerColor)} gradientMap={TOON_GRADIENT} />
                  {outline}
                </mesh>
              </group>
            );
          })}
    </>
  );
}

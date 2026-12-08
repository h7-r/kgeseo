import { useMemo } from "react";

import { pickOutlineValues } from "@/engine/leva/savedControls";
import { Interactable } from "@/lobby/AimTracker";
import { AimHighlight } from "@/lobby/AimHighlight";
import { moveDrawer, toggleLamp, type LobbyState } from "@/lobby/interactions";
import { MeasuredItem } from "@/lobby/ItemPlacement";
import { AutoCollider } from "@/station/layout/Colliders";
import Cabinet from "@/station/headquarters/cabinet/Cabinet";
import DeskLamp from "@/station/headquarters/DeskLamp";
import EvidenceBag from "@/station/headquarters/evidence/EvidenceBag";
import { EVIDENCE_ITEMS } from "@/station/headquarters/evidence/evidenceItems";
import EvidenceNumberTag from "@/station/headquarters/evidence/EvidenceNumberTag";
import { FLOOR_LAMP_AXIS, FLOOR_LAMP_URL, FLOOR_LAMP_MOUTH } from "@/station/headquarters/lampModels";
import PinBoard from "@/station/headquarters/PinBoard";
import Whiteboard from "@/station/headquarters/Whiteboard";
import type { StructureOutline } from "@/station/headquarters/HeadquartersShell";

import type {
  BoardControlValues,
  CabinetControlValues,
  ChairControlValues,
  CoatRackControlValues,
  DeskCommonValues,
  DeskValues,
} from "../controls/furnitureControls";
import type { ComputerControlValues, EvidenceControlValues } from "../controls/headquartersPropControls";
import type {
  CeilingLightValues,
  DeskLampControlValues,
  FloorLampValues,
  SurfaceValues,
} from "../controls/headquartersControls";
import type { CollisionValues, HighlightValues } from "../controls/systemControls";
import { computeCabinetDrawers, DRAWER_RIDERS } from "./cabinetDrawers";
import type { PickupLooks } from "./PickupItemModel";
import PickupItems from "./PickupItems";
import HeadquartersChairs from "./HeadquartersChairs";
import { CeilingLights, CoatRacks, Computers, Desks } from "./HeadquartersFurniture";
import HeadquartersStructure from "./HeadquartersStructure";
import type { PickupItem } from "./usePickupItems";

interface HeadquartersAreaProps {
  lobby: LobbyState;
  ceilingLight: CeilingLightValues;
  deskLamps: DeskLampControlValues;
  floorLamp: FloorLampValues;
  cabinets: CabinetControlValues;
  evidence: EvidenceControlValues;
  coatRacks: CoatRackControlValues;
  surface: SurfaceValues;
  structureOutline: StructureOutline;
  secretDoor: { z: number; width: number; height: number } | null;
  frontWallEndX: number;
  backWallEndX: number;
  deskCommon: DeskCommonValues;
  desks: readonly DeskValues[];
  computers: ComputerControlValues;
  chairs: ChairControlValues;
  boards: BoardControlValues;
  pickups: readonly PickupItem[];
  pickupLooks: PickupLooks;
  highlight: HighlightValues;
  collision: CollisionValues;
}

/** 수사본부실 — 조명·가구·소품·방 껍데기. 그리는 순서는 바꾸지 않는다. */
export default function HeadquartersArea({
  lobby,
  ceilingLight,
  deskLamps,
  floorLamp,
  cabinets,
  evidence,
  coatRacks,
  surface,
  structureOutline,
  secretDoor,
  frontWallEndX,
  backWallEndX,
  deskCommon,
  desks,
  computers,
  chairs,
  boards,
  pickups,
  pickupLooks,
  highlight,
  collision,
}: HeadquartersAreaProps) {
  const lamp = deskLamps.common;
  const lampOutline = useMemo(() => pickOutlineValues(lamp), [lamp]);
  const floorLampOutline = useMemo(() => pickOutlineValues(floorLamp), [floorLamp]);
  const cabinetOutline = useMemo(() => pickOutlineValues(cabinets.common), [cabinets.common]);
  const { pinBoard, whiteboard } = boards;
  const pinBoardOutline = useMemo(() => pickOutlineValues(pinBoard), [pinBoard]);
  const whiteboardOutline = useMemo(() => pickOutlineValues(whiteboard), [whiteboard]);

  // 손으로 만진 적이 없으면 Leva 공통값을 따른다
  const isLampOn = (id: string, fallback: boolean) => lobby.lamps[id] ?? fallback;
  const cabinetCommon = cabinets.common;
  const drawers = computeCabinetDrawers(cabinetCommon, cabinets.cabinets, lobby.drawers);

  return (
    <>
      <CeilingLights light={ceilingLight} isForcedOff={lamp.ceilingLightsOff} outline={structureOutline} />

      {/* 천장등을 끄고 이 좁은 빛 웅덩이만 남기면 「야간 수사」 톤이 된다 */}
      {deskLamps.lamps.map((stand, i) => (
        <group key={`lamp${i}`}>
          <Interactable
            id={`stand${i}`}
            radius={0.7}
            position={() => [stand.x, stand.baseY + lamp.height * stand.scale * 0.9, stand.z]}
            label={() => (isLampOn(`stand${i}`, lamp.on) ? "[E] 스탠드 끄기" : "[E] 스탠드 켜기")}
            run={() => toggleLamp(`stand${i}`, lamp.on)}
          />
          <AimHighlight
            id={`stand${i}`}
            color={highlight.color}
            strength={highlight.strength}
            grow={highlight.furnitureGrow}
            anchor={() => [stand.x, stand.baseY, stand.z]}
          >
            <MeasuredItem
              id={`stand${i}`}
              occupiesSpace
              remeasureKey={`${stand.x},${stand.z},${stand.baseY},${stand.rotation},${stand.scale},${lamp.height}`}
            >
              <DeskLamp
                outline={lampOutline}
                pos={[stand.x, stand.z]}
                baseY={stand.baseY}
                rot={stand.rotation}
                height={lamp.height * stand.scale}
                on={isLampOn(`stand${i}`, lamp.on)}
                bulb={lamp.bulbColor}
                body={lamp.bodyColor}
                inner={lamp.innerColor}
                intensity={lamp.intensity}
                spread={lamp.spread}
                shadeFloor={lamp.shadeFloor}
                shadow={lamp.shadow}
              />
            </MeasuredItem>
          </AimHighlight>
        </group>
      ))}

      {/* 장스탠드 — 같은 컴포넌트에 모델만 바꿔 바닥에 세운다 */}
      {floorLamp.visible && (
        <AutoCollider
          name="floorlamp"
          enabled={collision.enabled}
          margin={collision.margin}
          remeasureKey={`${floorLamp.x},${floorLamp.z},${floorLamp.rotation},${floorLamp.height}`}
        >
          <Interactable
            id="floorlamp"
            radius={0.8}
            position={() => [floorLamp.x, floorLamp.floorY + floorLamp.height * 0.9, floorLamp.z]}
            label={() => (isLampOn("floorlamp", floorLamp.on) ? "[E] 장스탠드 끄기" : "[E] 장스탠드 켜기")}
            run={() => toggleLamp("floorlamp", floorLamp.on)}
          />
          <DeskLamp
            outline={floorLampOutline}
            poleStretch={1.05}
            url={FLOOR_LAMP_URL}
            mouth={FLOOR_LAMP_MOUTH}
            axis={FLOOR_LAMP_AXIS}
            pos={[floorLamp.x, floorLamp.z]}
            baseY={floorLamp.floorY}
            rot={floorLamp.rotation}
            height={floorLamp.height}
            on={isLampOn("floorlamp", floorLamp.on)}
            bulb={lamp.bulbColor}
            body={lamp.bodyColor}
            inner={lamp.innerColor}
            intensity={floorLamp.intensity}
            spread={floorLamp.spread}
            shadeFloor={lamp.shadeFloor}
            shadow={lamp.shadow}
          />
        </AutoCollider>
      )}

      {/* 서류 캐비닛 셋 — 모델은 하나, 시드만 달라 얼룩·찌그러짐이 다르다 */}
      {cabinetCommon.visible &&
        cabinets.cabinets.map((cabinet, i) => (
          <AutoCollider
            key={`cab${i}`}
            name={`cab${i}`}
            enabled={collision.enabled}
            margin={collision.margin}
            remeasureKey={`${cabinet.x},${cabinet.z},${cabinet.rotation},${cabinetCommon.height}`}
          >
            <Interactable
              id={`cab${i}`}
              radius={0.8}
              position={() => drawers.handlePosition(i)}
              label={() => (drawers.isOpen(i) ? "[E] 서랍 닫기" : "[E] 서랍 열기")}
              run={() =>
                moveDrawer(`cab${i}`, drawers.row(i), cabinetCommon.wideOpen, drawers.isOpen(i) ? "close" : "open")
              }
            />
            <Cabinet
              outline={cabinetOutline}
              pos={[cabinet.x, cabinet.z]}
              rot={cabinet.rotation}
              seed={cabinet.seed}
              height={cabinetCommon.height}
              color={cabinetCommon.color}
              dentCount={cabinetCommon.dentCount}
              dentDepth={cabinetCommon.dentDepth}
              stainCount={cabinetCommon.stainCount}
              stainStrength={cabinetCommon.stainStrength}
              showLines={cabinetCommon.showLines}
              lineColor={cabinetCommon.lineColor}
              opening={drawers.opening(i)}
              drawerWear={cabinetCommon.drawerWear}
              aim={{ id: `cab${i}`, row: drawers.row(i), color: highlight.color, strength: highlight.strength }}
            />
          </AutoCollider>
        ))}

      <FixedEvidence evidence={evidence} riderOffset={drawers.riderOffset} />

      {/* 아래 memo 묶음에는 Leva 값 객체를 하나씩 넘긴다 — 묶은 객체는 렌더마다 새로 만들어져 memo 가 안 듣는다 */}
      <CoatRacks common={coatRacks.common} rack1={coatRacks.rack1} rack2={coatRacks.rack2} collision={collision} />

      <HeadquartersStructure
        surface={surface}
        outline={structureOutline}
        door={secretDoor}
        frontWallEndX={frontWallEndX}
        backWallEndX={backWallEndX}
      />

      <Desks desks={desks} common={deskCommon} collision={collision} />
      <Computers common={computers.common} monitors={computers.monitors} />
      <HeadquartersChairs chairs={chairs} lobby={lobby} highlight={highlight} />

      {/* 증거 핀보드 — 사진·메모를 붉은 실로 이어 놓은 판 */}
      <AutoCollider
        name="pinboard"
        enabled={collision.enabled}
        margin={collision.margin}
        remeasureKey={`${pinBoard.x},${pinBoard.z},${pinBoard.rotation},${pinBoard.size}`}
      >
        <PinBoard
          outline={pinBoardOutline}
          pos={[pinBoard.x, pinBoard.z]}
          rot={pinBoard.rotation}
          y={pinBoard.height}
          scale={pinBoard.size}
          cFrame={pinBoard.frameColor}
        />
      </AutoCollider>

      <AutoCollider
        name="whiteboard"
        enabled={collision.enabled}
        margin={collision.margin}
        remeasureKey={`${whiteboard.x},${whiteboard.z},${whiteboard.rotation},${whiteboard.size}`}
      >
        <Whiteboard
          outline={whiteboardOutline}
          pos={[whiteboard.x, whiteboard.z]}
          rot={whiteboard.rotation}
          y={whiteboard.height}
          scale={whiteboard.size}
          cFrame={whiteboard.frameColor}
        />
      </AutoCollider>

      <PickupItems items={pickups} lobby={lobby} looks={pickupLooks} highlight={highlight} />
    </>
  );
}

interface FixedEvidenceProps {
  evidence: EvidenceControlValues;
  riderOffset: (itemId: string) => [number, number];
}

/**
 * 그냥 놓여 있는 증거물(봉투·서랍 속 번호표). 나머지 번호표와 상자는 들 수 있어 PickupItems 가 그린다 —
 * 서랍에 실린 번호표만 집을 수 없고 서랍과 함께 움직여야 해서 여기 남는다.
 */
function FixedEvidence({ evidence: { common, items }, riderOffset }: FixedEvidenceProps) {
  const outline = useMemo(() => pickOutlineValues(common), [common]);
  if (!common.visible) return null;
  return (
    <>
      {EVIDENCE_ITEMS.map((item, i) => {
        const isFixedTag = item.kind === "numberTag" && DRAWER_RIDERS[item.id] !== undefined;
        if (item.kind !== "envelope" && !isFixedTag) return null;
        const pose = items[i];
        const [dx, dz] = riderOffset(item.id);
        return (
          <group
            key={item.id}
            position={[pose.x + dx, pose.height, pose.z + dz]}
            rotation={[0, pose.rotation, 0]}
            scale={common.size}
          >
            {item.kind === "envelope" && (
              <EvidenceBag
                caseNo={item.caseNo}
                item={item.item}
                outline={outline}
                thickness={"thickness" in pose ? pose.thickness : undefined}
                size={"size" in pose ? pose.size : undefined}
              />
            )}
            {item.kind === "numberTag" && <EvidenceNumberTag number={item.number ?? 2} outline={outline} />}
          </group>
        );
      })}
    </>
  );
}

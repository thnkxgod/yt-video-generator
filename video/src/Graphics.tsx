import React from "react";
import { AbsoluteFill, Easing, interpolate, spring, useCurrentFrame, useVideoConfig } from "remotion";

export type Graphic = (
  | { type: "number"; value: number; suffix: string; label: string }
  | { type: "timeline"; items: { when: string; what: string }[] }
  | { type: "versus"; left: string; right: string; link?: string } // link: VS, or और / या when they belong together
  | { type: "list"; title: string; items: string[] }
  | { type: "question"; text: string }
  | { type: "steps"; title: string; items: string[] }
  | { type: "percent"; value: number; label: string }
  | { type: "fact"; text: string }
  | { type: "quote"; text: string; who: string }
) & { at: number[] }; // frames, relative to the scene, when each part appears

const FONT = "'Nirmala UI', 'Noto Sans Devanagari', 'Segoe UI', sans-serif";
const YELLOW = "#ffd60a";
const CYAN = "#38e1ff";
const PINK = "#ff5d8f";
const clamp = { extrapolateLeft: "clamp", extrapolateRight: "clamp" } as const;
const card: React.CSSProperties = {
  background: "rgba(12,10,28,0.82)", border: "3px solid rgba(255,255,255,0.16)", boxShadow: "0 24px 60px rgba(0,0,0,0.5)",
};

const useUnit = () => {
  const { width, height } = useVideoConfig();
  return { unit: Math.min(width, height) / 1080, tall: height > width * 1.4, width, height };
};

const usePop = (at: number) => {
  const frame = useCurrentFrame();
  const { fps } = useVideoConfig();
  return spring({ frame: frame - at, fps, config: { damping: 12, stiffness: 160 } });
};

const Item: React.FC<{ at: number; from?: "left" | "right" | "below"; children: React.ReactNode; style?: React.CSSProperties }> = ({
  at, from = "below", children, style,
}) => {
  const frame = useCurrentFrame();
  const pop = usePop(at);
  const x = from === "left" ? -400 : from === "right" ? 400 : 0;
  const y = from === "below" ? 90 : 0;
  return (
    <div style={{ ...style, opacity: frame < at ? 0 : Math.min(1, pop * 1.4), transform: `translate(${x * (1 - pop)}px, ${y * (1 - pop)}px)` }}>
      {children}
    </div>
  );
};

const CountUp: React.FC<{ g: Extract<Graphic, { type: "number" }> }> = ({ g }) => {
  const frame = useCurrentFrame();
  const { unit, width } = useUnit();
  const at = g.at[0];
  const year = Number.isInteger(g.value) && g.value >= 1000 && g.value <= 2999;
  const p = 1 - Math.pow(1 - interpolate(frame, [at, at + 34], [0, 1], clamp), 3);
  const now = year ? g.value - Math.round((1 - p) * 40) : Number.isInteger(g.value) ? Math.round(g.value * p) : +(g.value * p).toFixed(1);
  const shown = now.toLocaleString("en-IN", { useGrouping: !year }) + g.suffix;
  const pop = usePop(at);
  return (
    <div style={{ textAlign: "center", transform: `scale(${0.6 + 0.4 * pop})` }}>
      <div
        style={{
          fontSize: Math.min(330 * unit, (width * 1.45) / Math.max(3, shown.length)), fontWeight: 900, color: YELLOW, lineHeight: 1.15,
          textShadow: `0 0 60px rgba(255,214,10,0.55), 0 14px 0 rgba(0,0,0,0.45)`,
        }}
      >
        {shown}
      </div>
      <div style={{ height: 14 * unit, width: `${p * 60}%`, margin: "0 auto", borderRadius: 20, background: CYAN }} />
      <Item at={at + 14} style={{ marginTop: 34 * unit, fontSize: 68 * unit, fontWeight: 800, color: "#fff" }}>{g.label}</Item>
    </div>
  );
};

const Timeline: React.FC<{ g: Extract<Graphic, { type: "timeline" }> }> = ({ g }) => {
  const frame = useCurrentFrame();
  const { unit } = useUnit();
  const grown = interpolate(frame, [g.at[0] - 4, g.at[g.at.length - 1] + 12], [0, 100], clamp);
  return (
    <div style={{ position: "relative", width: "86%", paddingLeft: 90 * unit }}>
      <div style={{ position: "absolute", left: 30 * unit, top: 0, width: 10 * unit, height: `${grown}%`, background: CYAN, borderRadius: 10 }} />
      {g.items.map((item, i) => (
        <Item key={i} at={g.at[i]} from="right" style={{ position: "relative", marginBottom: 30 * unit }}>
          <div
            style={{
              position: "absolute", left: -82 * unit, top: 52 * unit, width: 34 * unit, height: 34 * unit, borderRadius: "50%",
              background: YELLOW, boxShadow: `0 0 30px ${YELLOW}`,
            }}
          />
          <div style={{ ...card, borderRadius: 28, padding: `${16 * unit}px ${34 * unit}px` }}>
            <div style={{ fontSize: 92 * unit, fontWeight: 900, color: YELLOW }}>{item.when}</div>
            <div style={{ fontSize: 62 * unit, fontWeight: 700, color: "#fff" }}>{item.what}</div>
          </div>
        </Item>
      ))}
    </div>
  );
};

const Versus: React.FC<{ g: Extract<Graphic, { type: "versus" }> }> = ({ g }) => {
  const { unit, tall } = useUnit();
  const badge = usePop(g.at[0] + 8);
  const side = (text: string, color: string, at: number, from: "left" | "right") => (
    <Item at={at} from={from} style={{ flex: 1, width: tall ? "100%" : undefined }}>
      <div
        style={{
          ...card, borderColor: color, borderRadius: 40, padding: `${60 * unit}px ${30 * unit}px`, textAlign: "center",
          fontSize: 82 * unit, fontWeight: 900, color: "#fff", lineHeight: 1.3, background: `linear-gradient(160deg, ${color}55, rgba(12,10,28,0.9))`,
        }}
      >
        {text}
      </div>
    </Item>
  );
  return (
    <div style={{ display: "flex", flexDirection: tall ? "column" : "row", alignItems: "center", gap: 34 * unit, width: "88%" }}>
      {side(g.left, CYAN, g.at[0], "left")}
      <div
        style={{
          width: 170 * unit, height: 170 * unit, borderRadius: "50%", background: YELLOW, color: "#111", display: "flex",
          alignItems: "center", justifyContent: "center", fontSize: 74 * unit, fontWeight: 900, flexShrink: 0,
          transform: `scale(${badge}) rotate(-8deg)`,
        }}
      >
        {g.link ?? "VS"}
      </div>
      {side(g.right, PINK, g.at[1], "right")}
    </div>
  );
};

const List: React.FC<{ g: Extract<Graphic, { type: "list" }> }> = ({ g }) => {
  const { unit } = useUnit();
  return (
    <div style={{ width: "86%" }}>
      {g.title ? (
        <Item at={0} style={{ textAlign: "center", fontSize: 88 * unit, fontWeight: 900, color: YELLOW, marginBottom: 34 * unit }}>{g.title}</Item>
      ) : null}
      {g.items.map((text, i) => (
        <Item key={i} at={g.at[i]} from="left" style={{ marginBottom: 24 * unit }}>
          <div style={{ ...card, borderRadius: 30, display: "flex", alignItems: "center", gap: 30 * unit, padding: `${22 * unit}px ${30 * unit}px` }}>
            <div
              style={{
                width: 84 * unit, height: 84 * unit, borderRadius: 24, background: [YELLOW, CYAN, PINK, "#9dff70"][i % 4],
                color: "#111", display: "flex", alignItems: "center", justifyContent: "center", fontSize: 52 * unit, fontWeight: 900, flexShrink: 0,
              }}
            >
              ✓
            </div>
            <div style={{ fontSize: 70 * unit, fontWeight: 800, color: "#fff", lineHeight: 1.35 }}>{text}</div>
          </div>
        </Item>
      ))}
    </div>
  );
};

const Question: React.FC<{ g: Extract<Graphic, { type: "question" }> }> = ({ g }) => {
  const frame = useCurrentFrame();
  const { unit } = useUnit();
  const pop = usePop(g.at[0]);
  return (
    <div style={{ width: "84%", textAlign: "center", transform: `scale(${pop}) rotate(${Math.sin(frame / 14) * 1.2}deg)` }}>
      <div style={{ fontSize: 240 * unit, fontWeight: 900, color: YELLOW, lineHeight: 1, translate: `0 ${Math.sin(frame / 8) * 14}px` }}>?</div>
      <div style={{ ...card, borderRadius: 40, padding: `${40 * unit}px`, fontSize: 66 * unit, fontWeight: 800, color: "#fff", lineHeight: 1.45 }}>
        {g.text}
      </div>
      <Item at={g.at[0] + 22} style={{ marginTop: 30 * unit, fontSize: 90 * unit }}>💬 👇</Item>
    </div>
  );
};

const Steps: React.FC<{ g: Extract<Graphic, { type: "steps" }> }> = ({ g }) => {
  const { unit } = useUnit();
  return (
    <div style={{ width: "86%" }}>
      {g.title ? (
        <Item at={0} style={{ textAlign: "center", fontSize: 84 * unit, fontWeight: 900, color: YELLOW, marginBottom: 34 * unit }}>{g.title}</Item>
      ) : null}
      {g.items.map((text, i) => (
        <Item key={i} at={g.at[i]} from="right" style={{ marginBottom: 14 * unit }}>
          <div style={{ display: "flex", alignItems: "center", gap: 28 * unit }}>
            <div
              style={{
                width: 112 * unit, height: 112 * unit, borderRadius: "50%", background: CYAN, color: "#111", flexShrink: 0,
                display: "flex", alignItems: "center", justifyContent: "center", fontSize: 62 * unit, fontWeight: 900,
              }}
            >
              {i + 1}
            </div>
            <div style={{ ...card, flex: 1, borderRadius: 30, padding: `${20 * unit}px ${30 * unit}px`, fontSize: 62 * unit, fontWeight: 800, color: "#fff", lineHeight: 1.35 }}>
              {text}
            </div>
          </div>
          {i < g.items.length - 1 ? <div style={{ width: 8 * unit, height: 30 * unit, marginLeft: 52 * unit, background: CYAN, opacity: 0.6 }} /> : null}
        </Item>
      ))}
    </div>
  );
};

const Percent: React.FC<{ g: Extract<Graphic, { type: "percent" }> }> = ({ g }) => {
  const frame = useCurrentFrame();
  const { unit } = useUnit();
  const pop = usePop(g.at[0]);
  const p = 1 - Math.pow(1 - interpolate(frame, [g.at[0], g.at[0] + 34], [0, 1], clamp), 3);
  const size = 560 * unit;
  return (
    <div style={{ textAlign: "center", transform: `scale(${0.6 + 0.4 * pop})` }}>
      <div style={{ position: "relative", width: size, height: size, margin: "0 auto" }}>
        <svg width={size} height={size} viewBox="0 0 100 100" style={{ rotate: "-90deg" }}>
          <circle cx="50" cy="50" r="43" fill="rgba(12,10,28,0.8)" stroke="rgba(255,255,255,0.14)" strokeWidth="9" />
          <circle cx="50" cy="50" r="43" fill="none" stroke={YELLOW} strokeWidth="9" strokeLinecap="round" pathLength={100} strokeDasharray={`${g.value * p} 100`} />
        </svg>
        <div style={{ position: "absolute", inset: 0, display: "flex", alignItems: "center", justifyContent: "center", fontSize: 150 * unit, fontWeight: 900, color: "#fff" }}>
          {Math.round(g.value * p)}%
        </div>
      </div>
      <Item at={g.at[0] + 14} style={{ marginTop: 30 * unit, fontSize: 66 * unit, fontWeight: 800, color: "#fff" }}>{g.label}</Item>
    </div>
  );
};

const Fact: React.FC<{ g: Extract<Graphic, { type: "fact" }> }> = ({ g }) => {
  const frame = useCurrentFrame();
  const { unit } = useUnit();
  const pop = usePop(g.at[0]);
  const sweep = interpolate(frame, [g.at[0] + 10, g.at[0] + 28], [0, 100], clamp);
  return (
    <div style={{ width: "86%", textAlign: "center", transform: `scale(${pop})` }}>
      <div style={{ fontSize: 190 * unit, lineHeight: 1, rotate: `${Math.sin(frame / 10) * 6}deg` }}>💡</div>
      <div style={{ ...card, borderColor: YELLOW, borderRadius: 44, padding: `${54 * unit}px ${40 * unit}px`, fontSize: 76 * unit, fontWeight: 900, color: "#fff", lineHeight: 1.45 }}>
        {g.text}
        <div style={{ height: 14 * unit, width: `${sweep}%`, margin: `${24 * unit}px auto 0`, borderRadius: 20, background: YELLOW }} />
      </div>
    </div>
  );
};

const Quote: React.FC<{ g: Extract<Graphic, { type: "quote" }> }> = ({ g }) => {
  const { unit } = useUnit();
  const words = g.text.split(" ");
  const frame = useCurrentFrame();
  return (
    <div style={{ width: "84%" }}>
      <Item at={g.at[0]} style={{ fontSize: 300 * unit, lineHeight: 0.7, color: YELLOW, fontWeight: 900 }}>“</Item>
      <div style={{ fontSize: 80 * unit, fontWeight: 800, color: "#fff", lineHeight: 1.5, textAlign: "center", textShadow: "0 8px 30px rgba(0,0,0,0.8)" }}>
        {words.map((w, i) => (
          <span key={i} style={{ opacity: interpolate(frame, [g.at[0] + i * 4, g.at[0] + i * 4 + 8], [0.08, 1], clamp) }}>{w} </span>
        ))}
      </div>
      {g.who ? (
        <Item at={g.at[0] + words.length * 4 + 6} from="right" style={{ textAlign: "right", marginTop: 30 * unit, fontSize: 60 * unit, fontWeight: 700, color: CYAN }}>
          — {g.who}
        </Item>
      ) : null}
    </div>
  );
};

/** News mode: what someone said, as a broadcast quote card: who said it on a red bar, their words on a dark panel. */
const NewsQuote: React.FC<{ g: Extract<Graphic, { type: "quote" }> }> = ({ g }) => {
  const { unit } = useUnit();
  const frame = useCurrentFrame();
  const words = g.text.split(" ");
  const enter = interpolate(frame, [g.at[0], g.at[0] + 10], [0, 1], { ...clamp, easing: Easing.out(Easing.cubic) });
  return (
    <div style={{ width: "88%", transform: `translateX(${(1 - enter) * -30}%)`, opacity: enter }}>
      <div style={{ display: "inline-flex", alignItems: "center", gap: 14 * unit, background: "#e11d2e", color: "#fff",
        padding: `${12 * unit}px ${26 * unit}px`, fontSize: 48 * unit, fontWeight: 900, letterSpacing: 1 * unit }}>
        <span style={{ fontSize: 60 * unit, lineHeight: 0.6 }}>“</span>{g.who || "ON STREAM"}
      </div>
      <div style={{ background: "rgba(8,12,24,0.86)", borderLeft: `${10 * unit}px solid #e11d2e`, padding: `${30 * unit}px ${36 * unit}px`,
        fontSize: 68 * unit, fontWeight: 800, lineHeight: 1.35, color: "#fff", boxShadow: "0 18px 50px rgba(0,0,0,0.5)" }}>
        {words.map((w, i) => (
          <span key={i} style={{ opacity: interpolate(frame, [g.at[0] + 6 + i * 3, g.at[0] + 12 + i * 3], [0.1, 1], clamp) }}>{w} </span>
        ))}
      </div>
    </div>
  );
};

/** Drawn over the darkened picture, above the area kept for the captions. */
export const GraphicCard: React.FC<{ graphic: Graphic; news?: boolean }> = ({ graphic, news }) => {
  const { height, width, tall } = useUnit();
  return (
    <AbsoluteFill
      style={{
        top: height * 0.05, bottom: height * (tall ? 0.32 : width > height ? 0.22 : 0.26), height: "auto",
        alignItems: "center", justifyContent: "center", fontFamily: FONT,
      }}
    >
      {graphic.type === "number" ? <CountUp g={graphic} /> : null}
      {graphic.type === "timeline" ? <Timeline g={graphic} /> : null}
      {graphic.type === "versus" ? <Versus g={graphic} /> : null}
      {graphic.type === "list" ? <List g={graphic} /> : null}
      {graphic.type === "question" ? <Question g={graphic} /> : null}
      {graphic.type === "steps" ? <Steps g={graphic} /> : null}
      {graphic.type === "percent" ? <Percent g={graphic} /> : null}
      {graphic.type === "fact" ? <Fact g={graphic} /> : null}
      {graphic.type === "quote" ? (news ? <NewsQuote g={graphic} /> : <Quote g={graphic} />) : null}
    </AbsoluteFill>
  );
};

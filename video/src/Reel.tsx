import React from "react";
import {
  AbsoluteFill, Audio, Freeze, Img, interpolate, OffthreadVideo, Sequence, spring,
  staticFile, useCurrentFrame, useVideoConfig,
} from "remotion";
import { DepthPicture, Move } from "./DepthPicture";
import { Effects } from "./Effects";
import { Graphic, GraphicCard } from "./Graphics";

export interface Word { text: string; from: number; to: number }
export interface Shot {
  from: number; to: number; file: string; kind: "image" | "video" | "none";
  wide?: string; // the same picture with its sides continued, for landscape videos (factory/motion.py)
  depth?: string; move?: Move; // how near each part of the picture is, and how the camera moves
  mood: string; keyword: string; cue: number; words: Word[]; graphic?: Graphic;
}
export type Props = { frames: number; shots: Shot[]; thumbnailText: string; width?: number; height?: number;
  music?: string; musicMood?: string;
};
// A soft colour wash so that each mood also looks different.
const TINTS: Record<string, string> = {
  devotional: "#ff9d2e", mystery: "#3b3bd6", energetic: "#ff2e6c", calm: "#2ec4b6", sad: "#4a6fa5",
}

const FONT = "'Nirmala UI', 'Noto Sans Devanagari', 'Segoe UI', sans-serif";
const YELLOW = "#ffd60a";
const OVERLAP = 8;
const clamp = { extrapolateLeft: "clamp", extrapolateRight: "clamp" } as const;
const outline = (px: number): React.CSSProperties => ({ WebkitTextStroke: `${px}px #0a0a10`, paintOrder: "stroke fill" });

const Media: React.FC<{ shot: Shot; style?: React.CSSProperties; still?: boolean }> = ({ shot, style, still }) => {
  const { width, height } = useVideoConfig();
  const file = shot.wide ?? shot.file;
  // Wide frames crop a tall or square picture: keep the upper part, where faces usually are.
  const base: React.CSSProperties = { width: "100%", height: "100%", objectFit: "cover", objectPosition: width > height ? "50% 30%" : "50% 50%", ...style };
  if (shot.depth && shot.move && !still) {
    return <DepthPicture file={file} depth={shot.depth} move={shot.move} length={shot.to - shot.from + OVERLAP} style={base} />;
  }
  if (shot.kind === "video") return <OffthreadVideo muted src={staticFile(shot.file)} style={base} />;
  if (shot.kind === "image") return <Img src={staticFile(file)} style={base} />;
  return <AbsoluteFill style={{ background: "radial-gradient(circle at 50% 35%, #5b2a86, #12081f 60%, #05030a)" }} />;
};

const Scene: React.FC<{ shot: Shot; index: number }> = ({ shot, index }) => {
  const frame = useCurrentFrame();
  const { fps, width, height } = useVideoConfig();
  const gentle = width > height ? 0.4 : 1; // a wide frame has little height to spare: big zooms cut heads off
  const length = shot.to - shot.from;
  const cue = shot.cue - shot.from;
  const p = interpolate(frame, [0, length + OVERLAP], [0, 1], clamp);
  const kick = frame >= cue ? 0.08 * Math.exp(-(frame - cue) / 6) : 0;
  const [scale, x, y] = [
    [1.06 + 0.2 * p, 0, 0],
    [1.22, 5 - 10 * p, 0],
    [1.28 - 0.18 * p, 0, 0],
    [1.22, 0, -4 + 8 * p],
    [1.22, -5 + 10 * p, 0],
  ][index % 5].map((v, i) => (i === 0 ? 1 + (v - 1) * gentle : v * gentle));
  // A picture held for long gets a second, closer framing at a word near its middle, like a cut to another camera.
  const middle = shot.graphic || length < 3.6 * fps ? undefined
    : shot.words.map((w) => w.from - shot.from).find((at) => at >= length * 0.45 && at <= length * 0.75);
  const closer = middle !== undefined && frame >= middle;
  const enter = index === 0 ? 1 : spring({ frame, fps, config: { damping: 200 }, durationInFrames: OVERLAP });
  const transition: React.CSSProperties = [
    { opacity: enter, scale: `${1.4 - 0.4 * enter}` },
    { translate: `0 ${(1 - enter) * 100}%` },
    { clipPath: `circle(${enter * 120}% at 50% 45%)` },
    { translate: `${(1 - enter) * 100}% 0` },
    { clipPath: `polygon(0 0, ${enter * 220}% 0, ${enter * 220 - 100}% 100%, 0 100%)` }, // diagonal wipe
    { opacity: enter, scale: `${0.6 + 0.4 * enter}`, rotate: `${(1 - enter) * -9}deg` }, // spin in
    { clipPath: `inset(${(1 - enter) * 50}% 0 ${(1 - enter) * 50}% 0)` }, // curtain opening
    { opacity: enter, transform: `perspective(2000px) rotateY(${(1 - enter) * 70}deg)` }, // flip
  ][index % 8];

  return (
    <AbsoluteFill style={{ overflow: "hidden", ...transition }}>
      <AbsoluteFill style={closer ? { scale: `${1 + 0.22 * (gentle < 1 ? 0.5 : 1)}`, transformOrigin: `${index % 2 ? 58 : 42}% ${gentle < 1 ? 25 : 36}%` } : undefined}>
      <Media shot={shot} style={{ transform: shot.depth ? `scale(${1.01 + kick})` /* the depth motion already moves */ : `scale(${scale + kick}) translate(${x}%, ${y}%)`, filter: shot.graphic ? "blur(18px) brightness(0.38) saturate(1.3)" : "saturate(1.2) contrast(1.08)" }} />
      </AbsoluteFill>
      <Effects fx={shot.mood} cue={cue} seed={`s${index}`} />
      {shot.graphic ? <GraphicCard graphic={shot.graphic} /> : null}
    </AbsoluteFill>
  );
};

/** At most 3-4 words on screen, lit up exactly as they are spoken. */
const Captions: React.FC<{ words: Word[] }> = ({ words }) => {
  const frame = useCurrentFrame();
  const { fps, width, height } = useVideoConfig();
  const phrases: Word[][] = [];
  for (const word of words) {
    const last = phrases[phrases.length - 1];
    const prev = last?.[last.length - 1];
    if (!last || !prev || /[।,.?!…]$/.test(prev.text) || word.from - prev.to > 10) phrases.push([word]);
    else last.push(word);
  }
  // shared out evenly, so a phrase of five is 3 + 2 and never 4 + one lonely word
  const groups = phrases.flatMap((phrase) => {
    const parts = Math.ceil(phrase.length / 4);
    return Array.from({ length: parts }, (_, i) =>
      phrase.slice(Math.ceil((i * phrase.length) / parts), Math.ceil(((i + 1) * phrase.length) / parts)));
  });
  const group = [...groups].reverse().find((g) => frame >= g[0].from - 2);
  if (!group || frame > group[group.length - 1].to + 12) return null;
  const enter = spring({ frame: frame - group[0].from + 2, fps, config: { damping: 14, stiffness: 200 } });
  return (
    <div
      style={{
        position: "absolute", left: width * 0.06, right: width * 0.06, bottom: height * (height > width * 1.4 ? 0.22 : 0.09), display: "flex",
        flexWrap: "wrap", justifyContent: "center", gap: "6px 20px", fontFamily: FONT, fontSize: 82,
        fontWeight: 900, lineHeight: 1.3, transform: `scale(${interpolate(enter, [0, 1], [0.8, 1])})`,
      }}
    >
      {group.map((w, i) => {
        const active = frame >= w.from && frame < (group[i + 1]?.from ?? w.to + 12);
        return (
          <span
            key={w.from + w.text}
            style={{
              color: active ? "#111" : "#fff", background: active ? YELLOW : "transparent", borderRadius: 18,
              padding: "0 14px", rotate: active ? "-2deg" : "0deg", ...outline(active ? 0 : 11),
            }}
          >
            {w.text}
          </span>
        );
      })}
    </div>
  );
};

/** A sweep of warm light over every cut. */
const LightLeak: React.FC<{ index: number }> = ({ index }) => {
  const frame = useCurrentFrame();
  const x = interpolate(frame, [0, 18], [-60, 130], clamp);
  const color = ["255,170,60", "255,80,140", "80,200,255"][index % 3];
  return (
    <AbsoluteFill
      style={{
        mixBlendMode: "screen", opacity: interpolate(frame, [0, 5, 18], [0, 0.65, 0], clamp),
        background: `linear-gradient(105deg, transparent ${x - 30}%, rgba(${color},0.9) ${x}%, transparent ${x + 30}%)`,
      }}
    />
  );
};

export const Reel: React.FC<Props> = ({ frames, shots, music = "music.wav", musicMood = "" }) => {
  const frame = useCurrentFrame();
  const { width } = useVideoConfig();
  return (
    <AbsoluteFill style={{ background: "#05030a" }}>
      <Audio src={staticFile("narration.wav")} />
      {music ? <Audio src={staticFile(music)} volume={music === "music.wav" ? 0.18 : 0.14} loop /> : null}
      <Audio src={staticFile("sfx.wav")} volume={0.55} />
      {shots.map((shot, i) => (
        <Sequence key={i} from={shot.from} durationInFrames={shot.to - shot.from + OVERLAP}>
          <Scene shot={shot} index={i} />
        </Sequence>
      ))}
      {shots.slice(1).map((shot, i) => (
        <Sequence key={`l${i}`} from={Math.max(0, shot.from - 2)} durationInFrames={20}>
          <LightLeak index={i} />
        </Sequence>
      ))}
      <AbsoluteFill style={{ boxShadow: "inset 0 0 220px 40px rgba(0,0,0,0.55)" }} />
      {TINTS[musicMood] ? <AbsoluteFill style={{ background: TINTS[musicMood], opacity: 0.16, mixBlendMode: "soft-light" }} /> : null}
      <AbsoluteFill style={{ background: "linear-gradient(rgba(0,0,0,0.4), transparent 22%, transparent 55%, rgba(0,0,0,0.7))" }} />
      <Captions words={shots.flatMap((s) => s.words)} />
      <div style={{ position: "absolute", top: 0, left: 0, height: 12, background: YELLOW, width: (width * frame) / frames }} />
    </AbsoluteFill>
  );
};

export const Thumbnail: React.FC<Props> = ({ shots, thumbnailText }) => {
  const shot = shots.find((s) => s.kind !== "none" && !s.graphic) ?? shots[0];
  const words = thumbnailText.split(" ");
  const { width, height } = useVideoConfig();
  const unit = Math.min(width, height) / 1080;
  return (
    <AbsoluteFill style={{ background: "#05030a" }}>
      <Freeze frame={15}>
        <Media shot={shot} still style={{ filter: "saturate(1.45) contrast(1.15)", scale: "1.1" }} />
      </Freeze>
      <AbsoluteFill style={{ background: "linear-gradient(transparent 35%, rgba(0,0,0,0.85) 90%)" }} />
      <div style={{ position: "absolute", left: 60, right: 60, bottom: height * (height > width * 1.4 ? 0.17 : 0.07), textAlign: "center", fontFamily: FONT, fontWeight: 900, fontSize: 170 * unit, lineHeight: 1.18 }}>
        {words.map((w, i) => (
          <span key={i} style={{ display: "inline-block", margin: "0 18px", color: i % 2 ? YELLOW : "#fff", ...outline(22) }}>
            {w}
          </span>
        ))}
      </div>
    </AbsoluteFill>
  );
};

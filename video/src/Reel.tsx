import React from "react";
import {
  AbsoluteFill, Audio, Easing, Freeze, Img, interpolate, OffthreadVideo, Sequence, spring,
  staticFile, useCurrentFrame, useVideoConfig,
} from "remotion";
import { DepthPicture, Move } from "./DepthPicture";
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
  thumbHighlight?: string; thumbBadge?: string; thumbShot?: number; // the thumbnail's bright word, label and picture
  thumbImage?: string; // a picture made only for the thumbnail (content videos)
  thumbSubline?: string; // a short line under the big words that says what the video is about
  look?: string; // "news": a breaking-news look (fast whip cuts, flashes, a BREAKING tag)
};
// A soft colour wash so that each mood also looks different.
const TINTS: Record<string, string> = {
  devotional: "#ff9d2e", mystery: "#3b3bd6", energetic: "#ff2e6c", calm: "#2ec4b6", sad: "#4a6fa5",
}

const FONT = "'Nirmala UI', 'Noto Sans Devanagari', 'Segoe UI', sans-serif";
const YELLOW = "#ffd60a";
const OVERLAP = 12; // frames two pictures overlap: a slower, softer dissolve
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
  // AI video clips come out a little dark: lifted gently so the scene reads on a phone
  if (shot.kind === "video") return <OffthreadVideo muted src={staticFile(shot.file)} style={{ ...base, filter: `${base.filter ?? ""} brightness(1.18) contrast(1.06)` }} />;
  if (shot.kind === "image") return <Img src={staticFile(file)} style={base} />;
  return <AbsoluteFill style={{ background: "radial-gradient(circle at 50% 35%, #5b2a86, #12081f 60%, #05030a)" }} />;
};

const Scene: React.FC<{ shot: Shot; index: number; news?: boolean }> = ({ shot, index, news }) => {
  const frame = useCurrentFrame();
  const { fps, width, height } = useVideoConfig();
  const gentle = width > height ? 0.4 : 1; // a wide frame has little height to spare: big zooms cut heads off
  const length = shot.to - shot.from;
  const cue = shot.cue - shot.from;
  // the camera starts and stops softly (ease in and out), like a slow dolly, never at a constant mechanical speed
  const p = interpolate(frame, [0, length + OVERLAP], [0, 1], { ...clamp, easing: Easing.inOut(Easing.sin) });
  const kick = frame >= cue ? 0.025 * Math.exp(-(frame - cue) / 10) : 0; // a soft push on the key word
  // small, calm moves: a slow push in, a slow pull out, or a gentle drift
  const [scale, x, y] = [
    [1.04 + 0.08 * p, 0, 0],
    [1.1, 2.5 - 5 * p, 0],
    [1.13 - 0.08 * p, 0, 0],
    [1.1, 0, -2 + 4 * p],
    [1.1, -2.5 + 5 * p, 0],
  ][index % 5].map((v, i) => (i === 0 ? 1 + (v - 1) * gentle : v * gentle));
  // A picture held for long gets a second, closer framing at a word near its middle, like a cut to another camera.
  const middle = shot.graphic || length < 3.6 * fps ? undefined
    : shot.words.map((w) => w.from - shot.from).find((at) => at >= length * 0.45 && at <= length * 0.75);
  const closer = middle !== undefined ? interpolate(frame, [middle, middle + 24], [0, 1], { ...clamp, easing: Easing.inOut(Easing.sin) }) : 0;
  const enter = index === 0 ? 1 : spring({ frame, fps, config: { damping: 200 }, durationInFrames: OVERLAP });
  // Smooth, classic light transitions: a soft dissolve out of blur, with a warm glow passing over the cut (LightLeak).
  const soft = (1 - enter) * 8;
  // News: a fast whip in from the side with motion blur, then a hard stop (the picture snaps into place).
  const whip = index === 0 ? 1 : interpolate(frame, [0, 7], [0, 1], { ...clamp, easing: Easing.out(Easing.cubic) });
  const side = index % 2 ? -1 : 1;
  const transition: React.CSSProperties = news
    ? { translate: `${(1 - whip) * 12 * side}% 0`, scale: `${1 + (1 - whip) * 0.08}` }
    : [
    { opacity: enter, filter: `blur(${soft}px) brightness(${1 + (1 - enter) * 0.35})`, scale: `${1.04 - 0.04 * enter}` },
    { opacity: enter, filter: `blur(${soft}px) brightness(${1 + (1 - enter) * 0.35})` },
    { opacity: enter, filter: `blur(${soft}px) brightness(${1 + (1 - enter) * 0.35})`, translate: `0 ${(1 - enter) * 2}%` },
  ][index % 3];

  return (
    <AbsoluteFill style={{ overflow: "hidden", ...transition }}>
      <AbsoluteFill style={closer ? { scale: `${1 + 0.1 * closer * (gentle < 1 ? 0.5 : 1)}`, transformOrigin: `${index % 2 ? 58 : 42}% ${gentle < 1 ? 25 : 36}%` } : undefined}>
      <Media shot={shot} style={{ transform: shot.depth ? `scale(${1.01 + kick})` /* the depth motion already moves */ : `scale(${scale + kick}) translate(${x}%, ${y}%)`, filter: shot.graphic ? "blur(18px) brightness(0.38) saturate(1.3)" : "saturate(1.2) contrast(1.08)" }} />
      </AbsoluteFill>
      {/* no floating particles (bubbles, bokeh, coins, hearts...): they looked cheap; the look stays clean */}
      {shot.graphic ? <GraphicCard graphic={shot.graphic} news={news} /> : null}
    </AbsoluteFill>
  );
};

/** At most 3-4 words on screen, lit up exactly as they are spoken. */
const Captions: React.FC<{ words: Word[]; news?: boolean }> = ({ words, news }) => {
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
  if (news) {
    // News: a broadcast caption. A dark glass bar with a red edge, clean bold white words, the spoken word in
    // yellow and a little larger; each new line slides up softly. No outlines, no tilt.
    const rise = interpolate(frame - group[0].from + 2, [0, 6], [0, 1], { ...clamp, easing: Easing.out(Easing.cubic) });
    const unit = Math.min(width, height) / 1080;
    return (
      <div style={{ position: "absolute", left: width * 0.05, right: width * 0.05,
        bottom: height * (height > width * 1.4 ? 0.2 : 0.08), display: "flex", justifyContent: "center",
        opacity: rise, transform: `translateY(${(1 - rise) * 26 * unit}px)` }}>
        <div style={{ display: "flex", flexWrap: "wrap", justifyContent: "center", gap: `${4 * unit}px ${18 * unit}px`,
          background: "rgba(8,12,24,0.78)", borderLeft: `${10 * unit}px solid #e11d2e`, borderRadius: 14 * unit,
          padding: `${16 * unit}px ${30 * unit}px`, boxShadow: `0 ${10 * unit}px ${40 * unit}px rgba(0,0,0,0.45)`,
          fontFamily: FONT, fontSize: 72 * unit, fontWeight: 800, lineHeight: 1.25 }}>
          {group.map((w, i) => {
            const active = frame >= w.from && frame < (group[i + 1]?.from ?? w.to + 12);
            return (
              <span key={w.from + w.text} style={{ color: active ? "#ffd60a" : "#ffffff", display: "inline-block",
                transform: `scale(${active ? 1.06 : 1})`, textShadow: "0 2px 10px rgba(0,0,0,0.5)" }}>{w.text}</span>
            );
          })}
        </div>
      </div>
    );
  }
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

/** A fine moving film grain and soft dark corners: the clean "cinema" look of documentary channels. */
const Grain: React.FC = () => {
  const frame = useCurrentFrame();
  const shift = (frame * 37) % 100;
  return (
    <>
      <AbsoluteFill style={{ background: "radial-gradient(ellipse at 50% 45%, transparent 55%, rgba(0,0,0,0.42) 100%)" }} />
      <AbsoluteFill style={{ opacity: 0.07, mixBlendMode: "overlay", backgroundSize: "180px 180px",
        backgroundPosition: `${shift}px ${(shift * 7) % 100}px`,
        backgroundImage: "url(\"data:image/svg+xml;utf8,<svg xmlns='http://www.w3.org/2000/svg' width='180' height='180'><filter id='n'><feTurbulence type='fractalNoise' baseFrequency='0.9' numOctaves='2' stitchTiles='stitch'/></filter><rect width='100%' height='100%' filter='url(%23n)'/></svg>\")" }} />
    </>
  );
};

/** A soft glow of warm light over every cut: a wide, blurred light leak that blooms and fades (no hard edges). */
const LightLeak: React.FC<{ index: number }> = ({ index }) => {
  const frame = useCurrentFrame();
  const x = interpolate(frame, [0, 22], [-20, 120], { ...clamp, easing: Easing.inOut(Easing.sin) });
  const glow = interpolate(frame, [0, 7, 22], [0, 0.5, 0], { ...clamp, easing: Easing.inOut(Easing.sin) });
  const color = ["255,190,110", "255,140,170", "150,200,255"][index % 3];
  return (
    <AbsoluteFill style={{ mixBlendMode: "screen", opacity: glow, filter: "blur(40px)",
      background: `radial-gradient(ellipse 70% 90% at ${x}% 40%, rgba(${color},0.95), rgba(${color},0.35) 40%, transparent 70%)` }} />
  );
};

/** News: a broadcast wipe on every cut. Three slanted bars (red, white, navy) sweep across one after the other,
 *  cover the frame at the cut and leave on the other side, with a thin light streak at their edge. */
const NewsWipe: React.FC<{ index: number }> = ({ index }) => {
  const frame = useCurrentFrame();
  const dir = index % 2 ? -1 : 1;
  const bars = [
    { color: "#e11d2e", delay: 0 },
    { color: "#f5f7fb", delay: 2 },
    { color: "#0b1530", delay: 4 },
  ];
  return (
    <AbsoluteFill style={{ overflow: "hidden" }}>
      {bars.map((bar, i) => {
        const x = interpolate(frame - bar.delay, [0, 14], [-140, 140], { ...clamp, easing: Easing.inOut(Easing.cubic) });
        return (
          <div key={i} style={{ position: "absolute", top: "-20%", bottom: "-20%", width: "120%", left: "-10%",
            transform: `translateX(${x * dir}%) skewX(${-18 * dir}deg)`, background: bar.color,
            boxShadow: i === 0 ? `${dir * 24}px 0 60px rgba(255,60,80,0.55)` : undefined }} />
        );
      })}
    </AbsoluteFill>
  );
};

/** News: a red BREAKING NEWS tag with a blinking live dot, top left. */
const NewsTag: React.FC = () => {
  const frame = useCurrentFrame();
  const { width, height } = useVideoConfig();
  const unit = Math.min(width, height) / 1080;
  const enter = interpolate(frame, [0, 12], [0, 1], { ...clamp, easing: Easing.out(Easing.back(1.6)) });
  const blink = Math.floor(frame / 15) % 2 ? 0.35 : 1;
  return (
    <div style={{ position: "absolute", top: height * 0.05, left: 36 * unit, display: "flex", alignItems: "center",
      gap: 12 * unit, transform: `translateX(${(enter - 1) * 120}%)`, fontFamily: "'Segoe UI', 'Noto Sans', sans-serif",
      fontWeight: 900, fontSize: 38 * unit, letterSpacing: 2 * unit, color: "#fff" }}>
      <span style={{ background: "#e11d2e", padding: `${8 * unit}px ${18 * unit}px`, borderRadius: 8 * unit,
        display: "flex", alignItems: "center", gap: 12 * unit, boxShadow: "0 6px 24px rgba(0,0,0,0.45)" }}>
        <span style={{ width: 16 * unit, height: 16 * unit, borderRadius: "50%", background: "#fff", opacity: blink }} />
        BREAKING NEWS
      </span>
    </div>
  );
};

export const Reel: React.FC<Props> = ({ frames, shots, music = "music.wav", musicMood = "", look = "" }) => {
  const frame = useCurrentFrame();
  const { width } = useVideoConfig();
  const news = look === "news";
  return (
    <AbsoluteFill style={{ background: "#05030a" }}>
      <Audio src={staticFile("narration.wav")} />
      {music ? <Audio src={staticFile(music)} volume={music === "music.wav" ? (news ? 0.26 : 0.18) : 0.45} loop /> : null}
      <Audio src={staticFile("sfx.wav")} volume={0.55} />
      {shots.map((shot, i) => (
        <Sequence key={i} from={shot.from} durationInFrames={shot.to - shot.from + OVERLAP}>
          <Scene shot={shot} index={i} news={news} />
        </Sequence>
      ))}
      {shots.slice(1).map((shot, i) => (
        news
          ? <Sequence key={`n${i}`} from={Math.max(0, shot.from - 9)} durationInFrames={22}><NewsWipe index={i} /></Sequence>
          : <Sequence key={`l${i}`} from={Math.max(0, shot.from - 6)} durationInFrames={24}>
              <LightLeak index={i} />
            </Sequence>
      ))}
      <AbsoluteFill style={{ boxShadow: "inset 0 0 220px 40px rgba(0,0,0,0.55)" }} />
      {TINTS[musicMood] ? <AbsoluteFill style={{ background: TINTS[musicMood], opacity: 0.16, mixBlendMode: "soft-light" }} /> : null}
      <AbsoluteFill style={{ background: "linear-gradient(rgba(0,0,0,0.4), transparent 22%, transparent 55%, rgba(0,0,0,0.7))" }} />
      <Grain />
      {news ? <NewsTag /> : null}
      <Captions words={shots.flatMap((s) => s.words)} news={news} />
      <div style={{ position: "absolute", top: 0, left: 0, height: 12, background: news ? "#e11d2e" : YELLOW, width: (width * frame) / frames }} />
    </AbsoluteFill>
  );
};

// Colours of the thumbnail's label and glow, per music mood.
const BADGE: Record<string, string> = {
  news: "#e11d2e", mystery: "#7c3aed", facts: "#e11d48", energetic: "#ef4444", calm: "#0ea5a4", sad: "#2563eb", devotional: "#f97316",
};

/** News mode: a clean, professional esports/news thumbnail. The real photo sits on top, fully visible; the text has
 *  its own dark panel below (never over the faces): a straight red BREAKING NEWS bar, the headline with one word in
 *  yellow, and a line under it. No tilted meme text. */
const NewsThumbnail: React.FC<{ shot: Shot; words: string[]; bright: number; badge: string; subline: string; image: string }> = ({ shot, words, bright, badge, subline, image }) => {
  const { width, height } = useVideoConfig();
  const tall = height > width * 1.4;
  const unit = Math.min(width, height) / 1080;
  const RED = "#e11d2e";
  const photoH = height * (tall ? 0.58 : 0.62);
  const head = (words.join(" ").length > 22 ? 100 : 118) * unit;
  const label = badge.replace(/\p{Extended_Pictographic}/gu, "").trim();
  return (
    <AbsoluteFill style={{ background: "linear-gradient(#0b1020, #05070c)", overflow: "hidden" }}>
      <div style={{ position: "absolute", left: 0, right: 0, top: 0, height: photoH, overflow: "hidden" }}>
        {image ? <Img src={staticFile(image)} style={{ width: "100%", height: "100%", objectFit: "cover", objectPosition: "50% 30%",
          filter: "saturate(1.12) contrast(1.08)" }} /> : (
        <Freeze frame={15}>
          <Media shot={{ ...shot, wide: undefined, depth: undefined }} still
            style={{ objectFit: "cover", objectPosition: "50% 30%", filter: "saturate(1.12) contrast(1.08)" }} />
        </Freeze>)}
        <AbsoluteFill style={{ background: "linear-gradient(transparent 70%, rgba(5,7,12,0.85) 96%, #070a14)" }} />
      </div>
      <div style={{ position: "absolute", left: 0, right: 0, top: photoH - 6 * unit, height: 8 * unit, background: RED }} />
      <div style={{ position: "absolute", left: 56 * unit, right: 56 * unit, top: photoH + 20 * unit, bottom: 60 * unit,
        display: "flex", flexDirection: "column", justifyContent: "center", gap: 26 * unit }}>
        <div style={{ display: "flex", alignItems: "center", gap: 16 * unit, fontFamily: "'Segoe UI', 'Noto Sans', sans-serif",
          fontWeight: 900, color: "#fff" }}>
          <span style={{ background: RED, padding: `${12 * unit}px ${24 * unit}px`, borderRadius: 6 * unit, display: "flex",
            alignItems: "center", gap: 14 * unit, fontSize: 42 * unit, letterSpacing: 3 * unit }}>
            <span style={{ width: 16 * unit, height: 16 * unit, borderRadius: "50%", background: "#fff" }} /> BREAKING NEWS
          </span>
          {label ? <span style={{ fontFamily: FONT, fontSize: 40 * unit, fontWeight: 800, color: "#ffd60a" }}>{label}</span> : null}
        </div>
        <div style={{ fontFamily: FONT, fontWeight: 900, fontSize: head, lineHeight: 1.1, color: "#fff", letterSpacing: -1 * unit }}>
          {words.map((w, i) => <span key={i} style={{ color: i === bright ? "#ffd60a" : "#fff" }}>{w}{i < words.length - 1 ? " " : ""}</span>)}
        </div>
        {subline ? <div style={{ fontFamily: FONT, fontWeight: 600, fontSize: 48 * unit, lineHeight: 1.3, color: "#c9d0de",
          borderLeft: `${8 * unit}px solid ${RED}`, paddingLeft: 22 * unit }}>{subline}</div> : null}
      </div>
    </AbsoluteFill>
  );
};

export const Thumbnail: React.FC<Props> = ({ shots, thumbnailText, thumbHighlight = "", thumbBadge = "", thumbShot, thumbImage = "", thumbSubline = "", musicMood = "", look = "" }) => {
  const picked = thumbShot !== undefined ? shots[thumbShot] : undefined;
  const shot = picked && picked.kind !== "none" && !picked.graphic ? picked : shots.find((s) => s.kind !== "none" && !s.graphic) ?? shots[0];
  const words = thumbnailText.split(" ").filter(Boolean);
  const clean = (w: string) => w.replace(/[?!।,.:"'“”‘’]/g, "");
  // the word in the bright box: the one the AI chose, else the longest one
  const hi = words.findIndex((w) => thumbHighlight && clean(w) === clean(thumbHighlight));
  const bright = hi >= 0 ? hi : words.reduce((b, w, i) => (clean(w).length > clean(words[b]).length ? i : b), 0);
  const { width, height } = useVideoConfig();
  const tall = height > width * 1.4;
  const unit = Math.min(width, height) / 1080;
  const size = (words.length <= 2 ? 205 : words.length === 3 ? 180 : 160) * unit;
  const accent = BADGE[musicMood] ?? "#e11d48";
  if (look === "news") return <NewsThumbnail shot={shot} words={words} bright={bright} badge={thumbBadge} subline={thumbSubline} image={thumbImage} />;
  return (
    <AbsoluteFill style={{ background: "#05030a", overflow: "hidden" }}>
      {thumbImage ? (
        <Img src={staticFile(thumbImage)} style={{ width: "100%", height: "100%", objectFit: "cover",
          filter: "saturate(1.18) contrast(1.06)" }} />
      ) : (
        <Freeze frame={15}>
          <Media shot={shot} still style={{ filter: "saturate(1.55) contrast(1.22) brightness(1.06)", scale: "1.14" }} />
        </Freeze>
      )}
      {/* dark edges pull the eye to the middle; the bottom is darker so the words always read */}
      <AbsoluteFill style={{ background: "radial-gradient(ellipse at 50% 42%, transparent 45%, rgba(0,0,0,0.55) 100%)" }} />
      <AbsoluteFill style={{ background: `linear-gradient(transparent ${tall ? 42 : 30}%, rgba(0,0,0,0.9) ${tall ? 88 : 95}%)` }} />
      <AbsoluteFill style={{ background: `linear-gradient(0deg, ${accent}55, transparent 35%)`, mixBlendMode: "screen" }} />
      {thumbBadge ? (
        <div style={{ position: "absolute", top: height * (tall ? 0.075 : 0.07), left: 50 * unit, transform: "rotate(-3deg)",
          background: accent, color: "#fff", fontFamily: FONT, fontWeight: 900, fontSize: 70 * unit, padding: `${14 * unit}px ${34 * unit}px`,
          borderRadius: 22 * unit, boxShadow: `0 ${10 * unit}px ${34 * unit}px rgba(0,0,0,0.55)`, border: `${6 * unit}px solid #fff` }}>
          {thumbBadge}
        </div>
      ) : null}
      <div style={{ position: "absolute", left: 40 * unit, right: 40 * unit, bottom: height * (tall ? 0.2 : 0.08), textAlign: "center",
        fontFamily: FONT, fontWeight: 900, fontSize: size, lineHeight: 1.12, transform: "rotate(-2deg)" }}>
        {words.map((w, i) =>
          i === bright ? (
            <span key={i} style={{ display: "inline-block", margin: `${10 * unit}px ${14 * unit}px`, padding: `0 ${26 * unit}px ${10 * unit}px`,
              background: YELLOW, color: "#0a0a10", borderRadius: 18 * unit, transform: "rotate(-2deg)",
              boxShadow: `0 ${12 * unit}px 0 #0a0a10, 0 ${18 * unit}px ${40 * unit}px rgba(0,0,0,0.6)` }}>
              {w}
            </span>
          ) : (
            <span key={i} style={{ display: "inline-block", margin: `0 ${14 * unit}px`, color: "#fff", ...outline(18 * unit),
              textShadow: `0 ${10 * unit}px ${26 * unit}px rgba(0,0,0,0.85)` }}>
              {w}
            </span>
          ),
        )}
        {thumbSubline ? (
          <div style={{ marginTop: 26 * unit, display: "inline-block", transform: "rotate(2deg)", fontSize: 54 * unit,
            fontWeight: 800, lineHeight: 1.25, color: "#fff", background: "rgba(8,8,14,0.72)", padding: `${12 * unit}px ${28 * unit}px`,
            borderRadius: 16 * unit, borderLeft: `${10 * unit}px solid ${accent}`, boxShadow: `0 ${10 * unit}px ${30 * unit}px rgba(0,0,0,0.5)` }}>
            {thumbSubline}
          </div>
        ) : null}
      </div>
    </AbsoluteFill>
  );
};

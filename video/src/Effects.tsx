import React from "react";
import { AbsoluteFill, interpolate, random, useCurrentFrame, useVideoConfig } from "remotion";

const clamp = { extrapolateLeft: "clamp", extrapolateRight: "clamp" } as const;

interface ParticleStyle {
  count: number;
  colors: string[];
  size: [number, number];
  speed: number; // screen heights per 300 frames; negative rises
  sway: number;
  shape: "dot" | "streak" | "petal" | "coin" | "heart" | "confetti" | "star" | "puff" | "bubble" | "leaf" | "bokeh" | "meteor" | "spark" | "note" | "bit";
}

const PARTICLES: Record<string, ParticleStyle> = {
  fireworks: { count: 90, colors: ["#fde047", "#fb7185", "#60a5fa", "#4ade80"], size: [8, 16], speed: 0, sway: 0, shape: "spark" },
  sand: { count: 130, colors: ["#f5d08a", "#d4a15a"], size: [3, 8], speed: 0.35, sway: 220, shape: "dot" },
  notes: { count: 22, colors: ["#fde68a", "#a5f3fc", "#f9a8d4"], size: [34, 66], speed: -0.9, sway: 70, shape: "note" },
  tech: { count: 60, colors: ["#4ade80", "#22d3ee"], size: [16, 30], speed: 2.0, sway: 0, shape: "bit" },
  bubbles: { count: 36, colors: ["#bae6fd", "#e0f2fe"], size: [16, 64], speed: -0.8, sway: 40, shape: "bubble" },
  leaves: { count: 30, colors: ["#84cc16", "#65a30d", "#f59e0b"], size: [22, 42], speed: 0.9, sway: 130, shape: "leaf" },
  fireflies: { count: 34, colors: ["#fde047", "#bef264"], size: [6, 14], speed: -0.15, sway: 90, shape: "dot" },
  bokeh: { count: 18, colors: ["#fbbf24", "#f472b6", "#60a5fa"], size: [70, 190], speed: -0.2, sway: 60, shape: "bokeh" },
  meteors: { count: 12, colors: ["#e0f2fe"], size: [3, 6], speed: 3.5, sway: 0, shape: "meteor" },
  embers: { count: 70, colors: ["#ffb347", "#ff6a00", "#ffd966"], size: [4, 13], speed: -1.5, sway: 50, shape: "dot" },
  snow: { count: 90, colors: ["#ffffff", "#dbeafe"], size: [4, 14], speed: 0.8, sway: 70, shape: "dot" },
  rain: { count: 110, colors: ["#bfdbfe"], size: [2, 4], speed: 8, sway: 0, shape: "streak" },
  petals: { count: 42, colors: ["#ff7aa2", "#ffb3c6", "#ffd166"], size: [18, 34], speed: 1.1, sway: 110, shape: "petal" },
  coins: { count: 30, colors: ["#ffd54a", "#f5b301"], size: [26, 54], speed: 2.4, sway: 20, shape: "coin" },
  hearts: { count: 28, colors: ["#ff4d6d", "#ff8fa3"], size: [22, 48], speed: -1.1, sway: 60, shape: "heart" },
  confetti: { count: 80, colors: ["#ffd54a", "#4ade80", "#38bdf8", "#f472b6"], size: [10, 22], speed: 2.2, sway: 90, shape: "confetti" },
  stars: { count: 80, colors: ["#ffffff", "#fde68a"], size: [3, 12], speed: 0.05, sway: 6, shape: "star" },
  sparkles: { count: 46, colors: ["#fff3b0", "#ffffff"], size: [8, 24], speed: -0.4, sway: 30, shape: "star" },
  dust: { count: 45, colors: ["#fff7ed"], size: [3, 9], speed: -0.25, sway: 40, shape: "dot" },
  smoke: { count: 14, colors: ["#cbd5e1"], size: [220, 460], speed: -0.45, sway: 120, shape: "puff" },
  rays: { count: 40, colors: ["#fff1bd"], size: [4, 12], speed: -0.5, sway: 30, shape: "dot" },
  lightning: { count: 35, colors: ["#e0f2fe"], size: [3, 10], speed: -1.2, sway: 25, shape: "dot" },
};

const shapeStyle = (shape: ParticleStyle["shape"], size: number, color: string): React.CSSProperties => {
  switch (shape) {
    case "streak":
      return { width: size, height: size * 26, background: `linear-gradient(transparent, ${color})`, rotate: "8deg" };
    case "petal":
      return { width: size, height: size * 0.66, background: color, borderRadius: "100% 0 100% 0" };
    case "coin":
      return { width: size, height: size, background: color, borderRadius: "50%", border: "4px solid #a86b00" };
    case "confetti":
      return { width: size, height: size * 0.45, background: color };
    case "star":
      return { width: size, height: size, background: color, clipPath: "polygon(50% 0,60% 40%,100% 50%,60% 60%,50% 100%,40% 60%,0 50%,40% 40%)" };
    case "puff":
      return { width: size, height: size, background: `radial-gradient(circle, ${color}44 0%, transparent 68%)` };
    case "spark":
      return { width: size, height: size, borderRadius: "50%", background: color, boxShadow: `0 0 ${size * 2}px ${color}` };
    case "note":
      return { fontSize: size, color, lineHeight: 1, textShadow: `0 0 18px ${color}` };
    case "bit":
      return { fontSize: size, color, fontFamily: "monospace", fontWeight: 700 };
    case "bubble":
      return { width: size, height: size, borderRadius: "50%", border: `3px solid ${color}`, background: `radial-gradient(circle at 32% 28%, #ffffffcc 0 8%, ${color}22 30%, transparent 70%)` };
    case "leaf":
      return { width: size, height: size * 0.55, background: color, borderRadius: "0 100% 0 100%" };
    case "bokeh":
      return { width: size, height: size, borderRadius: "50%", background: `radial-gradient(circle, ${color}55 0%, ${color}22 55%, transparent 70%)` };
    case "meteor":
      return { width: size, height: size * 40, background: `linear-gradient(transparent, ${color})`, borderRadius: size, rotate: "35deg" };
    case "heart":
      return { fontSize: size, color, lineHeight: 1 };
    default:
      return { width: size, height: size, background: color, borderRadius: "50%", boxShadow: `0 0 ${size * 1.6}px ${color}` };
  }
};

/** Atmosphere that matches the spoken words; bursts in when the keyword is said. */
export const Effects: React.FC<{ fx: string; cue: number; seed: string }> = ({ fx, cue, seed }) => {
  const frame = useCurrentFrame();
  const { width, height } = useVideoConfig();
  const style = PARTICLES[fx] || PARTICLES.dust;
  const burst = interpolate(frame, [cue - 2, cue + 8], [0.35, 1], clamp);
  const flash = interpolate(frame, [cue, cue + 3, cue + 18], [0, 1, 0], clamp);
  const boltOn = fx === "lightning" && ((frame >= cue && frame < cue + 4) || (frame >= cue + 8 && frame < cue + 11));

  return (
    <AbsoluteFill style={{ pointerEvents: "none", overflow: "hidden" }}>
      {(fx === "rays" || fx === "sparkles") && (
        <AbsoluteFill style={{ mixBlendMode: "screen", opacity: 0.25 + 0.45 * burst }}>
          <div
            style={{
              position: "absolute",
              left: width / 2 - height,
              top: height * 0.12 - height,
              width: height * 2,
              height: height * 2,
              background: "repeating-conic-gradient(rgba(255,226,150,0.20) 0deg 4deg, transparent 4deg 16deg)",
              maskImage: "radial-gradient(circle, black 0%, transparent 62%)",
              WebkitMaskImage: "radial-gradient(circle, black 0%, transparent 62%)",
              rotate: `${frame * 0.18}deg`,
            }}
          />
        </AbsoluteFill>
      )}

      {Array.from({ length: style.count }, (_, i) => {
        const r = (k: string) => random(`${seed}-${fx}-${k}-${i}`);
        const depth = 0.35 + r("d") * 0.65;
        const size = style.size[0] + r("s") * (style.size[1] - style.size[0]);
        const travel = r("y") + (frame / 300) * style.speed * (0.5 + depth);
        let y = (((travel % 1) + 1) % 1) * (height + 500) - 250;
        let x = r("x") * width + Math.sin(frame * 0.04 + i) * style.sway * depth;
        let fade = 1;
        if (style.shape === "spark") {
          // groups of 18 sparks fly out from one point, again and again
          const group = Math.floor(i / 18);
          const t = ((frame + group * 17) % 50) / 50;
          const round = Math.floor((frame + group * 17) / 50);
          const centre = (k: string) => random(`${seed}-fw-${k}-${group}-${round}`);
          const reach = (1 - Math.pow(1 - t, 3)) * width * 0.24;
          const angle = ((i % 18) / 18) * Math.PI * 2;
          x = width * (0.18 + centre("x") * 0.64) + Math.cos(angle) * reach;
          y = height * (0.14 + centre("y") * 0.36) + Math.sin(angle) * reach + t * t * 120;
          fade = 1 - t;
        }
        const twinkle = style.shape === "star" || fx === "fireflies" ? 0.35 + 0.65 * Math.abs(Math.sin(frame * 0.09 + i)) : 1;
        const spin = style.shape === "petal" || style.shape === "confetti" || style.shape === "leaf" ? frame * (3 + r("r") * 5) + i * 40 : 0;
        return (
          <div
            key={i}
            style={{
              position: "absolute",
              left: x,
              top: y,
              opacity: depth * twinkle * burst * fade,
              transform: `rotate(${spin}deg) scaleX(${style.shape === "coin" ? Math.cos(frame * 0.18 + i) : 1})`,
              ...shapeStyle(style.shape, size * (0.6 + depth * 0.5), style.colors[i % style.colors.length]),
            }}
          >
            {style.shape === "heart" ? "♥" : style.shape === "note" ? (i % 2 ? "♪" : "♫") : style.shape === "bit" ? (random(`${seed}-b-${i}`) > 0.5 ? "1" : "0") : null}
          </div>
        );
      })}

      {fx === "embers" && (
        <AbsoluteFill
          style={{
            background: "linear-gradient(0deg, rgba(255,90,0,0.45), transparent 42%)",
            mixBlendMode: "screen",
            opacity: burst * (0.75 + 0.25 * Math.sin(frame * 0.5)),
          }}
        />
      )}

      {boltOn && (
        <AbsoluteFill>
          <AbsoluteFill style={{ background: "rgba(224,242,254,0.35)" }} />
          <svg width={width} height={height} viewBox="0 0 100 100" preserveAspectRatio="none">
            <polyline points="68,0 55,18 63,21 46,40 54,42 36,66" fill="none" stroke="#ffffff" strokeWidth="1" />
          </svg>
        </AbsoluteFill>
      )}

      {/* Shockwave + flash on the exact spoken keyword */}
      <AbsoluteFill style={{ background: "#fff8e1", opacity: flash * 0.22, mixBlendMode: "screen" }} />
      {frame >= cue && frame < cue + 22 && (
        <div
          style={{
            position: "absolute",
            left: width / 2,
            top: height * 0.42,
            width: interpolate(frame - cue, [0, 22], [80, width * 1.7]),
            aspectRatio: "1",
            borderRadius: "50%",
            border: "6px solid rgba(255,255,255,0.85)",
            translate: "-50% -50%",
            opacity: interpolate(frame - cue, [0, 22], [0.8, 0]),
          }}
        />
      )}
    </AbsoluteFill>
  );
};

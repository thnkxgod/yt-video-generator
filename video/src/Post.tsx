import React from "react";
import { AbsoluteFill, Img, staticFile, useVideoConfig } from "remotion";

// A photo post for the Facebook page: the photo on top fading into black, and below it a few lines of Hindi text,
// centred, with the key words in yellow. Words to colour are wrapped in *stars* in postText.
export type PostProps = { postImage: string; postText: string; postBrand?: string; postFocus?: string; postLogo?: string };

const FONT = "'Nirmala UI', 'Noto Sans Devanagari', 'Segoe UI', sans-serif";
const YELLOW = "#ffc21a";

export const Post: React.FC<PostProps> = ({ postImage, postText, postBrand = "", postFocus = "50% 25%", postLogo = "" }) => {
  const { width, height } = useVideoConfig();
  const unit = width / 1080;
  const parts = postText.split(/(\*[^*]+\*)/g).filter(Boolean);
  const length = postText.replace(/\*/g, "").length;
  const size = (length < 90 ? 54 : length < 140 ? 48 : length < 190 ? 43 : 39) * unit;
  return (
    <AbsoluteFill style={{ background: "#000" }}>
      <div style={{ position: "absolute", left: 0, right: 0, top: 0, height: height * 0.7, overflow: "hidden" }}>
        <Img src={staticFile(postImage)} style={{ width: "100%", height: "100%", objectFit: "cover", objectPosition: postFocus }} />
        <div style={{ position: "absolute", inset: 0,
          background: "linear-gradient(rgba(0,0,0,0) 55%, rgba(0,0,0,0.75) 82%, #000 100%)" }} />
      </div>
      <div style={{ position: "absolute", left: 70 * unit, right: 70 * unit, top: height * 0.66, bottom: 70 * unit,
        display: "flex", alignItems: "center", justifyContent: "center" }}>
        <p style={{ margin: 0, textAlign: "center", color: "#fff", fontFamily: FONT, fontWeight: 700, fontSize: size,
          lineHeight: 1.42, textShadow: "0 2px 10px rgba(0,0,0,0.6)" }}>
          {parts.map((p, i) => p.startsWith("*")
            ? <span key={i} style={{ color: YELLOW }}>{p.slice(1, -1)}</span>
            : <span key={i}>{p}</span>)}
        </p>
      </div>
      {postLogo ? <Img src={staticFile(postLogo)} style={{ position: "absolute", right: 26 * unit, bottom: 22 * unit,
        width: 118 * unit, opacity: 0.95, filter: "drop-shadow(0 2px 6px rgba(0,0,0,0.7))" }} /> : null}
      {postBrand && !postLogo ? <div style={{ position: "absolute", right: 34 * unit, bottom: 26 * unit, color: "rgba(255,255,255,0.55)",
        fontFamily: FONT, fontWeight: 600, fontSize: 24 * unit, letterSpacing: 1 }}>{postBrand}</div> : null}
    </AbsoluteFill>
  );
};

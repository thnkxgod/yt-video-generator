import React, { useEffect, useRef, useState } from "react";
import { continueRender, delayRender, Img, staticFile, useCurrentFrame, useVideoConfig } from "remotion";

export type Move = "push" | "orbit" | "rise" | "pull";

const BASE_SEC = 3.4; // a scene this long gets the normal amount of movement
const MOST = 1.5; // longer scenes move further, so they do not look slow; beyond this the picture starts to stretch

const VERTEX = `
attribute vec2 corner;
varying vec2 at;
void main() {
  at = vec2(corner.x + 1.0, 1.0 - corner.y) / 2.0;
  gl_Position = vec4(corner, 0.0, 1.0);
}`;

// Every output point looks for the picture point that lands on it; near things (bright in the depth map) move more.
const FRAGMENT = `
precision highp float;
varying vec2 at;
uniform sampler2D picture, depth;
uniform vec2 size, cover, shift;
uniform float zoom, deep;

vec2 inPicture(vec2 p) { return (p / size - 0.5) * cover + 0.5; }

void main() {
  vec2 centre = size / 2.0, here = at * size, from = here;
  float near = texture2D(depth, here / size).r - 0.45;  // the depth map covers the frame, not the whole picture
  for (int i = 0; i < 6; i++) {
    from = centre + (here - centre) / (zoom * (1.0 + deep * near)) + shift * near;
    near = (near + texture2D(depth, from / size).r - 0.45) / 2.0;  // half steps settle at edges
  }
  gl_FragColor = texture2D(picture, inPicture(from));
}`;

const load = (file: string) => new Promise<HTMLImageElement>((resolve, reject) => {
  const image = new Image();
  image.crossOrigin = "anonymous";
  image.onload = () => resolve(image);
  image.onerror = () => reject(new Error(`Could not load ${file}`));
  image.src = staticFile(file);
});

const setup = (canvas: HTMLCanvasElement, picture: HTMLImageElement, depth: HTMLImageElement) => {
  const gl = canvas.getContext("webgl", { preserveDrawingBuffer: true });
  if (!gl) return null;
  const program = gl.createProgram()!;
  for (const [type, source] of [[gl.VERTEX_SHADER, VERTEX], [gl.FRAGMENT_SHADER, FRAGMENT]] as const) {
    const shader = gl.createShader(type)!;
    gl.shaderSource(shader, source);
    gl.compileShader(shader);
    gl.attachShader(program, shader);
  }
  gl.linkProgram(program);
  if (!gl.getProgramParameter(program, gl.LINK_STATUS)) return null;
  gl.useProgram(program);
  gl.bindBuffer(gl.ARRAY_BUFFER, gl.createBuffer());
  gl.bufferData(gl.ARRAY_BUFFER, new Float32Array([-1, -1, 1, -1, -1, 1, 1, 1]), gl.STATIC_DRAW);
  const corner = gl.getAttribLocation(program, "corner");
  gl.enableVertexAttribArray(corner);
  gl.vertexAttribPointer(corner, 2, gl.FLOAT, false, 0, 0);
  [picture, depth].forEach((image, unit) => {
    gl.activeTexture(gl.TEXTURE0 + unit);
    gl.bindTexture(gl.TEXTURE_2D, gl.createTexture());
    for (const [key, value] of [[gl.TEXTURE_WRAP_S, gl.CLAMP_TO_EDGE], [gl.TEXTURE_WRAP_T, gl.CLAMP_TO_EDGE],
      [gl.TEXTURE_MIN_FILTER, gl.LINEAR], [gl.TEXTURE_MAG_FILTER, gl.LINEAR]]) gl.texParameteri(gl.TEXTURE_2D, key, value);
    gl.texImage2D(gl.TEXTURE_2D, 0, gl.RGB, gl.RGB, gl.UNSIGNED_BYTE, image);
  });
  const at = (name: string) => gl.getUniformLocation(program, name);
  gl.uniform1i(at("picture"), 0);
  gl.uniform1i(at("depth"), 1);
  return { gl, at };
};

/** A still picture with depth motion, drawn on the graphics card when there is one (else by the processor). */
export const DepthPicture: React.FC<{
  file: string; depth: string; move: Move; length: number; style?: React.CSSProperties;
}> = ({ file, depth, move, length, style }) => {
  const frame = useCurrentFrame();
  const video = useVideoConfig();
  const { fps } = video;
  // The pictures are about 720 wide, so drawing more points adds nothing and costs much without a graphics card.
  const scale = Math.min(1, 720 / Math.min(video.width, video.height));
  const width = Math.round(video.width * scale), height = Math.round(video.height * scale);
  const canvas = useRef<HTMLCanvasElement>(null);
  const scene = useRef<ReturnType<typeof setup>>(null);
  const picture = useRef<[number, number]>([1, 1]);
  const [ready, setReady] = useState(false);
  const [handle] = useState(() => delayRender(`depth motion for ${file}`));

  useEffect(() => {
    Promise.all([load(file), load(depth)]).then(([image, map]) => {
      picture.current = [image.width, image.height];
      scene.current = setup(canvas.current!, image, map);
      setReady(true);
    }).catch((error) => { console.error(error); setReady(true); });
    return () => { scene.current?.gl.getExtension("WEBGL_lose_context")?.loseContext(); };
  }, [file, depth]);

  useEffect(() => {
    if (!ready) return;
    const drawn = scene.current;
    if (drawn) {
      const { gl, at } = drawn;
      const p = Math.min(1, frame / Math.max(1, length - 1));
      const e = p * p * (3 - 2 * p); // start and stop gently
      const strength = Math.min(MOST, Math.max(1, length / fps / BASE_SEC));
      const unit = Math.min(width, height) / 720;
      let zoom = 1.09, deep = 0, x = 0, y = 0;
      if (move === "push" || move === "pull") {
        const t = move === "push" ? e : 1 - e;
        zoom = 1.07 + 0.04 * t * strength; // zoom hides the edges
        deep = 0.11 * t * strength;
      } else if (move === "orbit") {
        x = (e - 0.5) * 62 * unit * strength;
        deep = 0.04 * e;
      } else {
        y = (0.5 - e) * 70 * unit * strength;
        deep = 0.06 * e;
      }
      // the part of the picture that fills the frame, like object-fit: cover
      const [w, h] = picture.current;
      const fill = Math.max(width / w, height / h);
      gl.uniform2f(at("size"), width, height);
      gl.uniform2f(at("cover"), width / (w * fill), height / (h * fill));
      gl.uniform2f(at("shift"), x, y);
      gl.uniform1f(at("zoom"), zoom);
      gl.uniform1f(at("deep"), deep);
      gl.drawArrays(gl.TRIANGLE_STRIP, 0, 4);
    }
    continueRender(handle);
  }, [ready, frame, length, move, width, height, fps, handle]);

  // no WebGL at all: the plain picture is better than a black screen
  if (ready && !scene.current) return <Img src={staticFile(file)} style={style} />;
  return <canvas ref={canvas} width={width} height={height} style={style} />;
};

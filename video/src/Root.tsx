import React from "react";
import { Composition, Still } from "remotion";
import { Props, Reel, Thumbnail } from "./Reel";
import { Post, PostProps } from "./Post";

const noPost: PostProps = { postImage: "", postText: "" };

const empty: Props = { frames: 90, shots: [], thumbnailText: "" };

export const Root: React.FC = () => (
  <>
    <Composition
      id="Reel"
      component={Reel}
      width={1080}
      height={1920}
      fps={30}
      durationInFrames={90}
      defaultProps={empty}
      calculateMetadata={({ props }) => ({ durationInFrames: props.frames, width: props.width ?? 1080, height: props.height ?? 1920 })}
    />
    <Still
      id="Thumbnail"
      component={Thumbnail}
      width={1080}
      height={1920}
      defaultProps={empty}
      calculateMetadata={({ props }) => ({ width: props.width ?? 1080, height: props.height ?? 1920 })}
    />
    <Still id="Post" component={Post} width={1080} height={1350} defaultProps={noPost} />
  </>
);

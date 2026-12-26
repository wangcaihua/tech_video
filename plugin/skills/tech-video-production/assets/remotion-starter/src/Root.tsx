import React, {useMemo} from 'react';
import {AbsoluteFill, Composition, useCurrentFrame} from 'remotion';
import {ShellHUD} from './components/ShellHUD';
import {CUSTOM_SHOT_COMPONENTS} from './scenes/custom';
import {TEMPLATE_REGISTRY} from './templates/TemplateRegistry';
import {getTheme} from './theme';
import {SingleShotRenderProps} from './types';
import {computeCameraTransform, computeTransitionStyle} from './utils/continuity';

export const ShotRenderer: React.FC<SingleShotRenderProps> = ({shot, chapter, streamContext}) => {
  const localFrame = useCurrentFrame();
  const palette = useMemo(
    () => getTheme(streamContext.theme, streamContext.style, streamContext.styleDimensions),
    [streamContext.theme, streamContext.style, streamContext.styleDimensions],
  );
  const tpl = shot.template ?? 'title-hero';
  const SceneComp =
    tpl === 'custom'
      ? CUSTOM_SHOT_COMPONENTS[shot.id]
      : TEMPLATE_REGISTRY[tpl] ?? TEMPLATE_REGISTRY['title-hero'];

  const cameraState = computeCameraTransform(localFrame, shot.durationInFrames, shot.camera);
  const transitionState = computeTransitionStyle(
    localFrame,
    shot.durationInFrames,
    shot.transitionIn,
    shot.transitionOut,
    streamContext.fps,
  );
  const combinedTransform =
    [transitionState.transform, cameraState.transform].filter((t) => t && t !== 'none').join(' ') || 'none';

  return (
    <AbsoluteFill
      style={{
        backgroundColor: palette.bgDeep,
        WebkitFontSmoothing: 'antialiased',
        textRendering: 'geometricPrecision',
      }}
    >
      <ShellHUD streamContext={streamContext} shot={shot} chapter={chapter} localFrame={localFrame}>
        {SceneComp ? (
          <div
            style={{
              width: '100%',
              height: '100%',
              opacity: transitionState.opacity,
              transform: combinedTransform,
              transformOrigin: 'center center',
              WebkitFontSmoothing: 'antialiased',
              textRendering: 'geometricPrecision',
              backfaceVisibility: combinedTransform !== 'none' ? 'hidden' : undefined,
            }}
          >
            <SceneComp
              shot={shot}
              chapter={chapter}
              theme={streamContext.theme}
              style={streamContext.style}
              styleDimensions={streamContext.styleDimensions}
            />
          </div>
        ) : null}
      </ShellHUD>
    </AbsoluteFill>
  );
};

const SAMPLE_PROPS: SingleShotRenderProps = {
  shot: {
    id: 'shot-01',
    index: 1,
    chapterId: 'ch1',
    title: 'Course Opening',
    sourceBadge: 'starter/template',
    template: 'title-hero',
    templateProps: {
      headline: 'Remotion Course Starter',
      subtitle: '80/20 Template-Driven + Custom Hero Pipeline',
      tags: ['1080p30', 'Metal GPU', 'VideoToolbox'],
    },
    audioFile: 'audio/shots/shot-01.wav',
    startFrame: 0,
    durationInFrames: 180,
    durationSec: 6,
    beatFrames: [8],
    segments: [
      {index: 0, startSec: 0.25, endSec: 5.3, durationSec: 5.05, startFrame: 8, endFrame: 159, text: '欢迎来到课程导览。'},
    ],
  },
  chapter: {id: 'ch1', index: 1, title: 'Introduction', color: '#3B82F6', shotCount: 1},
  streamContext: {
    fps: 30,
    totalShots: 1,
    theme: 'dark-tech',
    chaptersMeta: [{id: 'ch1', index: 1, title: 'Introduction', color: '#3B82F6', shotCount: 1}],
    shotPosInChapter: 0,
  },
  width: 1920,
  height: 1080,
};

export const RemotionRoot: React.FC = () => {
  return (
    <Composition
      id="ShotRenderer"
      component={ShotRenderer}
      durationInFrames={SAMPLE_PROPS.shot.durationInFrames}
      fps={SAMPLE_PROPS.streamContext.fps}
      width={SAMPLE_PROPS.width}
      height={SAMPLE_PROPS.height}
      defaultProps={SAMPLE_PROPS}
      calculateMetadata={({props}) => ({
        durationInFrames: props.shot.durationInFrames,
        fps: props.streamContext.fps,
        width: props.width,
        height: props.height,
      })}
    />
  );
};

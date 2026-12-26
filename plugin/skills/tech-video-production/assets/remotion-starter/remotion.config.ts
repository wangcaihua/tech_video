import os from 'node:os';
import {Config} from '@remotion/cli/config';

const cpuCount = os.cpus().length;

if (process.platform === 'darwin') {
  Config.setChromiumOpenGlRenderer('angle');
}

Config.setCodec('h264');
// Use 'if-possible' so Apple Silicon uses VideoToolbox hardware encoding while gracefully
// falling back if multi-worker renders saturate the VideoToolbox session pool.
Config.setHardwareAcceleration('if-possible');
Config.setVideoBitrate('8M');
Config.setVideoImageFormat('png');
Config.setConcurrency(Math.min(10, Math.max(2, cpuCount - 2)));
Config.setOverwriteOutput(true);

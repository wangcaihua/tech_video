import type {SegmentFocus} from '../types';

export interface ItemSyncState {
  isCurrent: boolean;
  isRevealed: boolean;
  isPast: boolean;
  isOverview: boolean;
  revealBeat: number;
}

export interface EdgeSyncState {
  isHighlighted: boolean;
  isRevealed: boolean;
  isOverview: boolean;
}

export function matchesFocus(
  focus: SegmentFocus | undefined,
  itemIdx: number,
  itemId?: string,
): boolean {
  if (focus === undefined || focus === 'none') {
    return false;
  }
  if (focus === 'all') {
    return true;
  }
  if (typeof focus === 'number') {
    return focus === itemIdx;
  }
  if (typeof focus === 'string') {
    return itemId !== undefined && focus === itemId;
  }
  if (Array.isArray(focus)) {
    return focus.some((target) => {
      if (typeof target === 'number') {
        return target === itemIdx;
      }
      if (typeof target === 'string') {
        return itemId !== undefined && target === itemId;
      }
      return false;
    });
  }
  return false;
}

export function resolveItemSyncState(
  segments: Array<{focus?: SegmentFocus}> | undefined,
  _beatFrames: number[],
  currentBeat: number,
  itemIdx: number,
  itemId?: string,
): ItemSyncState {
  const segList = Array.isArray(segments) ? segments : [];
  const hasExplicitFocus = segList.some((seg) => seg != null && seg.focus !== undefined);

  if (hasExplicitFocus) {
    const clampedBeat = Math.max(0, Math.min(currentBeat, Math.max(0, segList.length - 1)));
    const curFocus = segList[clampedBeat]?.focus;
    const isOverview = curFocus === 'all';
    const isCurrent = !isOverview && matchesFocus(curFocus, itemIdx, itemId);

    let revealBeat = segList.length;
    for (let b = 0; b < segList.length; b++) {
      if (matchesFocus(segList[b]?.focus, itemIdx, itemId)) {
        revealBeat = b;
        break;
      }
    }

    const isRevealed = currentBeat >= revealBeat;
    const isPast = isRevealed && !isCurrent && !isOverview;
    return {
      isCurrent,
      isRevealed,
      isPast,
      isOverview,
      revealBeat,
    };
  }

  // Legacy implicit mode (no explicit focus on any segment): 1:1 with beat, NO beat+1 spoiler
  const revealBeat = itemIdx;
  const isCurrent = itemIdx === currentBeat;
  const isRevealed = itemIdx <= currentBeat;
  const isPast = itemIdx < currentBeat;
  return {
    isCurrent,
    isRevealed,
    isPast,
    isOverview: false,
    revealBeat,
  };
}

export function resolveEdgeSyncState(
  segments: Array<{focus?: SegmentFocus}> | undefined,
  beatFrames: number[],
  currentBeat: number,
  fromId: string,
  toId: string,
  fromIdx: number,
  toIdx: number,
): EdgeSyncState {
  const fromState = resolveItemSyncState(segments, beatFrames, currentBeat, fromIdx, fromId);
  const toState = resolveItemSyncState(segments, beatFrames, currentBeat, toIdx, toId);

  if (fromState.isOverview || toState.isOverview) {
    return {
      isHighlighted: false,
      isRevealed: true,
      isOverview: true,
    };
  }

  if (toState.isCurrent || (fromState.isCurrent && toState.isCurrent)) {
    return {
      isHighlighted: true,
      isRevealed: true,
      isOverview: false,
    };
  }

  if (fromState.isRevealed && toState.isRevealed) {
    return {
      isHighlighted: false,
      isRevealed: true,
      isOverview: false,
    };
  }

  return {
    isHighlighted: false,
    isRevealed: false,
    isOverview: false,
  };
}

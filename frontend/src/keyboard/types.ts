export interface FocusPanel {
  id: string;
  element: HTMLElement;
  order?: number;
}

export interface FocusTarget {
  id: string;
  panelId: string | null;
  element: HTMLElement;
  order?: number;
}

export interface HintItem {
  id: string;
  label: string;
  element: HTMLElement;
  rect: DOMRect;
}

export interface FocusRegistryOptions {
  rootRef?: React.RefObject<HTMLElement | null>;
  alphabet?: readonly string[];
  enabled?: boolean;
  onHintModeChange?: (active: boolean) => void;
  onFocusChange?: (panelId: string | null, targetId: string | null) => void;
}

export interface FocusRegistryState {
  activePanelId: string | null;
  activeTargetId: string | null;
  isHintMode: boolean;
  typedQuery: string;
  hints: HintItem[];
  announcement: string;
}

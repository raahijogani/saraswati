export interface CommandAction {
  id: string;
  label: string;
  keywords?: string[];
  disabled?: boolean;
  disabledReason?: string;
  loading?: boolean;
  onSelect?: () => void;
  group?: string;
}

export interface CommandPaletteProps {
  open: boolean;
  onOpenChange: (open: boolean) => void;
  actions: CommandAction[];
  triggerRef?: React.RefObject<HTMLElement | null>;
  priorElementRef?: React.MutableRefObject<HTMLElement | null>;
}

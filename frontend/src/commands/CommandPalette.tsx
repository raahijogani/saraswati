import { useRef, useMemo } from "react";
import * as Dialog from "@radix-ui/react-dialog";
import { Command } from "cmdk";
import type { CommandPaletteProps, CommandAction } from "./types";
import { isTargetEligible } from "../keyboard/dom";

export function CommandPalette({
  open,
  onOpenChange,
  actions,
  triggerRef,
  priorElementRef,
}: CommandPaletteProps): JSX.Element {
  const pendingActionRef = useRef<(() => void) | null>(null);

  const handleSelect = (action: CommandAction) => {
    if (action.disabled || action.loading) {
      return;
    }

    pendingActionRef.current = () => {
      action.onSelect?.();
    };
    onOpenChange(false);
  };

  const handleCloseAutoFocus = (e: Event) => {
    e.preventDefault();

    if (pendingActionRef.current) {
      const runAction = pendingActionRef.current;
      pendingActionRef.current = null;
      runAction();
      return;
    }

    // Cancellation via Escape, outside click, or shortcut toggle
    const prior = priorElementRef?.current;
    if (priorElementRef) {
      priorElementRef.current = null;
    }

    const isPriorConnected = prior ? (prior.isConnected ?? document.contains(prior)) : false;
    if (prior && isPriorConnected && isTargetEligible(prior) && typeof prior.focus === "function") {
      prior.focus();
    } else if (
      triggerRef?.current &&
      (triggerRef.current.isConnected ?? document.contains(triggerRef.current)) &&
      isTargetEligible(triggerRef.current) &&
      typeof triggerRef.current.focus === "function"
    ) {
      triggerRef.current.focus();
    }
  };

  const groupedActions = useMemo(() => {
    const groups: Record<string, CommandAction[]> = {};
    for (const action of actions) {
      const groupName = action.group || "Commands";
      if (!groups[groupName]) {
        groups[groupName] = [];
      }
      groups[groupName].push(action);
    }
    return groups;
  }, [actions]);

  return (
    <Dialog.Root open={open} onOpenChange={onOpenChange}>
      <Dialog.Portal>
        <Dialog.Overlay className="fixed inset-0 z-50 bg-background/80" />
        <Dialog.Content
          className="fixed left-1/2 top-1/2 z-50 w-full max-w-lg -translate-x-1/2 -translate-y-1/2 rounded-md border border-foreground/20 bg-background text-foreground font-serif shadow-none focus:outline-none overflow-hidden"
          onCloseAutoFocus={handleCloseAutoFocus}
        >
          <Dialog.Title className="sr-only">Command Palette</Dialog.Title>
          <Dialog.Description className="sr-only">
            Search and execute commands
          </Dialog.Description>

          <Command
            label="Search commands"
            className="flex h-full w-full flex-col overflow-hidden bg-background text-foreground font-serif"
          >
            <div className="flex items-center border-b border-foreground/20 px-3">
              <label htmlFor="command-palette-search-input" className="sr-only">
                Search commands
              </label>
              <Command.Input
                id="command-palette-search-input"
                aria-label="Search commands"
                placeholder="Type a command or search..."
                autoFocus
                className="flex h-11 w-full bg-transparent py-3 text-xs text-foreground placeholder:text-foreground/40 focus:outline-none font-serif"
              />
            </div>

            <Command.List
              className="max-h-72 overflow-y-auto p-2 font-serif focus:outline-none"
              role="listbox"
            >
              <Command.Empty className="py-6 text-center text-xs text-foreground/50 font-serif">
                No commands found.
              </Command.Empty>

              {Object.entries(groupedActions).map(([groupName, items]) => (
                <Command.Group
                  key={groupName}
                  heading={groupName}
                  className="px-1 py-1.5 text-xs text-foreground font-serif [&_[cmdk-group-heading]]:text-[10px] [&_[cmdk-group-heading]]:uppercase [&_[cmdk-group-heading]]:tracking-widest [&_[cmdk-group-heading]]:text-accent [&_[cmdk-group-heading]]:font-bold [&_[cmdk-group-heading]]:px-2 [&_[cmdk-group-heading]]:py-1"
                >
                  {items.map((action) => (
                    <Command.Item
                      key={action.id}
                      value={`${action.label} ${action.keywords?.join(" ") ?? ""}`}
                      disabled={action.disabled || action.loading}
                      onSelect={() => handleSelect(action)}
                      data-action-id={action.id}
                      className="relative flex cursor-pointer select-none items-center justify-between rounded px-2.5 py-2 text-xs text-foreground outline-none aria-disabled:cursor-not-allowed aria-disabled:opacity-40 data-[selected=true]:bg-accent/20 data-[selected=true]:text-accent font-serif"
                    >
                      <span className="font-serif">{action.label}</span>
                      {action.loading ? (
                        <span
                          className="text-[10px] text-foreground/50 font-serif"
                          aria-live="polite"
                        >
                          Loading...
                        </span>
                      ) : action.disabled && action.disabledReason ? (
                        <span className="text-[10px] text-foreground/50 font-serif">
                          {action.disabledReason}
                        </span>
                      ) : null}
                    </Command.Item>
                  ))}
                </Command.Group>
              ))}
            </Command.List>
          </Command>
        </Dialog.Content>
      </Dialog.Portal>
    </Dialog.Root>
  );
}

import { useId, useLayoutEffect, useRef, useState, type KeyboardEvent } from 'react';
import { createPortal } from 'react-dom';
import { Check, ChevronDown } from 'lucide-react';

interface Option {
  value: string;
  label: string;
  disabled?: boolean;
}

interface OptionGroup {
  label: string;
  identifier?: string;
  options: readonly Option[];
}

interface SelectMenuProps {
  options: readonly (Option | OptionGroup)[];
  value: string;
  onChange: (value: string) => void;
  'aria-label': string;
  'aria-disabled'?: boolean;
  'aria-describedby'?: string;
  'aria-invalid'?: boolean;
  id?: string;
  className?: string;
  disabled?: boolean;
  placeholder?: string;
}

const MENU_GAP = 6;
const MAX_MENU_HEIGHT = 272;

export function SelectMenu({
  options, value, onChange, id, className, disabled, placeholder = 'Select…', 'aria-label': label, 'aria-disabled': ariaDisabled,
  'aria-describedby': describedBy, 'aria-invalid': invalid,
}: SelectMenuProps) {
  const listId = useId();
  const triggerRef = useRef<HTMLButtonElement>(null);
  const listRef = useRef<HTMLDivElement>(null);
  const activeRef = useRef<HTMLDivElement>(null);
  const search = useRef({ text: '', time: 0 });
  const [open, setOpen] = useState(false);
  const [activeIndex, setActiveIndex] = useState(0);
  const [placement, setPlacement] = useState({ top: 0, left: 0, width: 0, height: 0 });

  const entries = options.flatMap((option) => 'options' in option ? [...option.options] : [option]);
  const available = entries.filter((option) => !option.disabled);
  const selected = entries.find((option) => option.value === value);
  const active = available[activeIndex];
  const triggerDisabled = disabled || available.length === 0;
  const menuDisabled = triggerDisabled || ariaDisabled;
  const expanded = open && !menuDisabled;
  const optionIds = new Map(entries.map((option, index) => [option, `${listId}-${index}`]));

  useLayoutEffect(() => {
    if (!expanded) return;
    const trigger = triggerRef.current;
    const list = listRef.current;
    if (!trigger || !list) return;

    function positionMenu(event?: Event) {
      if (!trigger || !list || (event?.target instanceof Node && list.contains(event.target))) return;
      const anchor = trigger.getBoundingClientRect();
      const viewport = window.visualViewport;
      const viewportTop = viewport?.offsetTop ?? 0;
      const viewportBottom = viewportTop + (viewport?.height ?? window.innerHeight);
      const below = viewportBottom - anchor.bottom - MENU_GAP;
      const above = anchor.top - viewportTop - MENU_GAP;
      list.style.width = `${anchor.width}px`;
      const desiredHeight = Math.min(MAX_MENU_HEIGHT, list.scrollHeight + 2);
      const openAbove = below < desiredHeight && above > below;
      const height = Math.max(0, Math.min(desiredHeight, Math.floor(openAbove ? above : below)));
      const top = openAbove ? anchor.top - MENU_GAP - height : anchor.bottom + MENU_GAP;
      setPlacement({ top, left: anchor.left, width: anchor.width, height });
    }

    function closeOnOutsideClick(event: PointerEvent) {
      if (event.target instanceof Node && !trigger?.contains(event.target) && !list?.contains(event.target)) {
        setOpen(false);
      }
    }

    const visibility = new IntersectionObserver(([entry]) => {
      if (!entry.isIntersecting) setOpen(false);
    });
    visibility.observe(trigger);
    positionMenu();
    window.addEventListener('resize', positionMenu);
    window.addEventListener('scroll', positionMenu, true);
    window.visualViewport?.addEventListener('resize', positionMenu);
    window.visualViewport?.addEventListener('scroll', positionMenu);
    document.addEventListener('pointerdown', closeOnOutsideClick);
    return () => {
      visibility.disconnect();
      window.removeEventListener('resize', positionMenu);
      window.removeEventListener('scroll', positionMenu, true);
      window.visualViewport?.removeEventListener('resize', positionMenu);
      window.visualViewport?.removeEventListener('scroll', positionMenu);
      document.removeEventListener('pointerdown', closeOnOutsideClick);
    };
  }, [expanded]);

  useLayoutEffect(() => {
    const list = listRef.current;
    const option = activeRef.current;
    if (!expanded || !list || !option) return;
    const current = option.getBoundingClientRect();
    const viewport = list.getBoundingClientRect();
    const header = option.closest('.select-menu-group')?.querySelector<HTMLElement>('.select-menu-group-label');
    const headerHeight = Math.min(header?.offsetHeight ?? 0, Math.max(0, viewport.height - current.height));
    const visibleTop = viewport.top + headerHeight;
    if (current.top < visibleTop) {
      list.scrollTop -= visibleTop - current.top;
    } else if (current.bottom > viewport.bottom) {
      list.scrollTop += current.bottom - viewport.bottom;
    }
  }, [expanded, activeIndex, placement.height]);

  function openAt(index: number) {
    if (menuDisabled) return;
    setActiveIndex(index);
    setOpen(true);
  }

  function select(option: Option) {
    if (menuDisabled || option.disabled) return;
    if (option.value !== value) onChange(option.value);
    setOpen(false);
    triggerRef.current?.focus();
  }

  function handleKey(event: KeyboardEvent<HTMLButtonElement>) {
    if (menuDisabled) {
      setOpen(false);
      return;
    }
    const selectedIndex = Math.max(0, available.findIndex((option) => option.value === value));
    switch (event.key) {
      case 'ArrowDown':
      case 'ArrowUp': {
        event.preventDefault();
        const step = event.key === 'ArrowDown' ? 1 : -1;
        openAt(expanded ? Math.min(available.length - 1, Math.max(0, activeIndex + step)) : selectedIndex);
        break;
      }
      case 'Home':
      case 'End':
        event.preventDefault();
        openAt(event.key === 'Home' ? 0 : available.length - 1);
        break;
      case 'Enter':
      case ' ':
        if (expanded && active) {
          event.preventDefault();
          select(active);
        }
        break;
      case 'Escape':
        if (expanded) {
          event.preventDefault();
          event.stopPropagation();
          setOpen(false);
        }
        break;
      case 'Tab':
        setOpen(false);
        break;
      default: {
        if (event.key.length !== 1 || event.ctrlKey || event.altKey || event.metaKey) break;
        const now = Date.now();
        const text = (now - search.current.time < 700 ? search.current.text : '') + event.key.toLocaleLowerCase();
        search.current = { text, time: now };
        const match = available.findIndex((option) => option.label.toLocaleLowerCase().startsWith(text));
        if (match >= 0) {
          event.preventDefault();
          if (expanded) setActiveIndex(match);
          else select(available[match]);
        }
      }
    }
  }

  function renderOption(option: Option) {
    const isSelected = selected === option;
    const isActive = active === option;
    return (
      <div
        key={option.value}
        id={optionIds.get(option)}
        ref={isActive ? activeRef : undefined}
        className={`select-menu-option${isActive ? ' active' : ''}`}
        role="option"
        aria-selected={isSelected}
        aria-disabled={option.disabled || undefined}
        data-value={option.value}
        onMouseDown={(event) => event.preventDefault()}
        onClick={() => select(option)}
      >
        <span>{option.label}</span>
        {isSelected && <Check size={15} aria-hidden="true" />}
      </div>
    );
  }

  return (
    <span className={`select-menu-field${className ? ' ' + className : ''}`} onClick={(event) => event.stopPropagation()}>
      <button
        id={id}
        ref={triggerRef}
        type="button"
        className="select-menu-trigger"
        role="combobox"
        aria-label={label}
        aria-disabled={ariaDisabled || undefined}
        aria-describedby={describedBy}
        aria-invalid={invalid}
        aria-controls={expanded ? listId : undefined}
        aria-expanded={expanded}
        aria-activedescendant={expanded && active ? optionIds.get(active) : undefined}
        disabled={triggerDisabled}
        onKeyDown={handleKey}
        onClick={() => expanded ? setOpen(false) : openAt(Math.max(0, available.findIndex((option) => option.value === value)))}
      >
        <span>{selected?.label ?? placeholder}</span>
        <ChevronDown size={16} aria-hidden="true" />
      </button>
      {expanded && createPortal(
        <div
          id={listId}
          ref={listRef}
          role="listbox"
          aria-label={label}
          className="select-menu-popup"
          style={{ top: placement.top, left: placement.left, width: placement.width, maxHeight: placement.height }}
        >
          {options.map((option, index) => 'options' in option ? (
            <div key={index} className="select-menu-group" role="group"
              aria-label={option.identifier ? `${option.label} (${option.identifier})` : option.label}>
              <div className="select-menu-group-label" aria-hidden="true">
                <span>{option.label}</span>
                {option.identifier && <span className="select-menu-group-id">{option.identifier}</span>}
              </div>
              {option.options.map(renderOption)}
            </div>
          ) : renderOption(option))}
        </div>,
        triggerRef.current?.closest('dialog') ?? document.body,
      )}
    </span>
  );
}

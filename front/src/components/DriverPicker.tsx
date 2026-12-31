import { oddsText } from '../pages/predictions/betting';
import { useLanguage as usePageLanguage } from '../helpers/language';
import { useEffect, useId, useRef, useState } from "react";
import { createPortal } from "react-dom";
import { DriverPortrait } from './DriverPortrait';
import { homeTeamIdentity } from "../pages/index/team-identity";
import "./driver-picker.css";

export type PickerDriver = { odds?:number; code: string; name: string; constructorName?: string; imageUrl?: string; disabled?: boolean };

function Portrait({ driver, season }: { driver: PickerDriver; season: number }) {
  return <DriverPortrait code={driver.code} name={driver.name} season={season} src={driver.imageUrl} className="driver-picker-avatar" />;
}

export function DriverPicker({ drivers, value, season, label, disabled, onChange, variant = 'field', marker }: {
  drivers: PickerDriver[]; value: string; season: number; label: string; disabled?: boolean; onChange: (code: string) => void;
  variant?: 'field' | 'slot'; marker?: string;
}) {
  const { t: translatePage, locale } = usePageLanguage();
  const [open, setOpen] = useState(false);
  // A deadline may pass while the panel is still open.
  if (open && disabled) setOpen(false);
  const [search, setSearch] = useState("");
  const [position, setPosition] = useState({ top: 0, left: 0, width: 360, maxHeight: 500 });
  const trigger = useRef<HTMLButtonElement>(null);
  const panel = useRef<HTMLDivElement>(null);
  const input = useRef<HTMLInputElement>(null);
  const title = useId();
  const selected = drivers.find(driver => driver.code === value);
  const filtered = drivers.filter(driver => `${driver.name} ${driver.code} ${driver.constructorName || ""}`.toLocaleLowerCase().includes(search.trim().toLocaleLowerCase()));
  useEffect(() => {
    if (!open) return;
    const triggerElement = trigger.current!;
    const update = () => {
      const rect = triggerElement.getBoundingClientRect();
      const width = Math.min(Math.max(rect.width, 340), window.innerWidth - 24);
      const below = window.innerHeight - rect.bottom - 20;
      const height = Math.min(520, Math.max(below, rect.top - 20), window.innerHeight - 32);
      setPosition({ width, left: Math.max(12, Math.min(rect.left, window.innerWidth - width - 12)),
        top: below >= height ? rect.bottom + 6 : Math.max(12, rect.top - height - 6), maxHeight: height });
    };
    update();
    const previous = document.body.style.overflow;
    document.body.style.overflow = "hidden";
    // Keep the mobile keyboard closed until the user taps search.
    if (window.matchMedia("(min-width: 701px)").matches) input.current?.focus();
    else panel.current?.focus();
    const dismiss = (event: Event) => {
      event.preventDefault();
      setOpen(false);
    };
    document.addEventListener("turbotears-back", dismiss);
    window.addEventListener("resize", update);
    return () => {
      document.body.style.overflow = previous;
      document.removeEventListener("turbotears-back", dismiss);
      window.removeEventListener("resize", update);
      triggerElement.focus();
    };
  }, [open]);
  const close = () => setOpen(false);
  return <div className={`driver-picker${variant === 'slot' ? ' driver-picker--slot' : ''}`}>
    <button type="button" ref={trigger} className="driver-picker-trigger" aria-label={`${label}: ${selected?.name || value || translatePage("Выберите пилота")}${selected?.odds ? " "+oddsText(selected.odds,locale) : ""}`}
      data-team={variant === 'slot' && selected?.constructorName ? homeTeamIdentity('', selected.constructorName) : undefined}
      data-filled={variant === 'slot' && Boolean(value) || undefined}
      aria-haspopup="dialog" aria-expanded={open} disabled={disabled} onClick={() => { setSearch(""); setOpen(true); }}>
      {variant === 'slot' ? <>
        <span className="prediction-slot-marker" aria-hidden="true">{marker}</span>
        {selected && <Portrait key={`${season}:${selected.code}`} driver={selected} season={season} />}
        <span className="prediction-slot-copy">
          {value ? <><small>{translatePage(label)} {selected?.odds && <b className="tt-odds">{oddsText(selected.odds,locale)}</b>}</small><strong>{selected?.name || value}</strong>{selected?.constructorName && <span>{selected.constructorName}</span>}</> : <strong>{translatePage(label)}</strong>}
        </span>
        <span className="prediction-slot-action" aria-hidden="true"><svg width="20" height="20" viewBox="0 0 24 24" fill="none" stroke="currentColor" strokeWidth="1.65" strokeLinecap="round" strokeLinejoin="round"><path d={value ? 'm9 5 7 7-7 7' : 'M12 5v14M5 12h14'} /></svg></span>
      </> : <>
        {selected && <Portrait key={`${season}:${selected.code}`} driver={selected} season={season} />}
        <span>{selected?.name || value || translatePage("Выберите пилота")}</span><span aria-hidden="true">⌄</span>
      </>}
    </button>
    {open && createPortal(<div className="driver-picker-overlay" onClick={event => { if (event.target === event.currentTarget) close(); }}>
      <div ref={panel} role="dialog" aria-modal="true" aria-labelledby={title} tabIndex={-1} className="driver-picker-panel" style={position}
        onKeyDown={event => {
          if (event.key === "Escape") { event.preventDefault(); close(); }
          const controls = Array.from(panel.current!.querySelectorAll<HTMLElement>("button:not(:disabled), input"));
          const index = controls.indexOf(document.activeElement as HTMLElement);
          if (event.key === "Tab") {
            event.preventDefault(); controls[(index + (event.shiftKey ? -1 : 1) + controls.length) % controls.length]?.focus();
          }
          if (event.key === "ArrowDown" || event.key === "ArrowUp") {
            event.preventDefault(); controls[(index + (event.key === "ArrowDown" ? 1 : -1) + controls.length) % controls.length]?.focus();
          }
        }}>
        <div className="driver-picker-handle" />
        <header><div><h2 id={title}>{translatePage("Выберите пилота")}</h2><small>{translatePage(label)}</small></div><button type="button" aria-label={translatePage("Закрыть выбор пилота")} onClick={close}>×</button></header>
        <input ref={input} className="driver-picker-search" aria-label={translatePage("Поиск пилота")} placeholder={translatePage("Имя, команда или код")} value={search} onChange={event => setSearch(event.target.value)} />
        <div className="driver-picker-list">
          {!filtered.length && <p role="status">{translatePage("Пилоты не найдены")}</p>}
          {filtered.map(driver => <button type="button" key={driver.code} className={`driver-picker-option ${driver.code === value ? "is-selected" : ""}`}
            disabled={driver.disabled} aria-pressed={driver.code === value} onClick={() => { onChange(driver.code); close(); }}>
            <Portrait key={`${season}:${driver.code}`} driver={driver} season={season} />
            <span className="driver-picker-name"><strong>{driver.name}</strong><small>{driver.disabled ? translatePage("Уже выбран на другое место") : driver.constructorName}</small></span>
            <span className="driver-picker-code">{driver.odds?<b className="tt-odds">{oddsText(driver.odds,locale)}</b>:driver.code}</span><span aria-hidden="true">{driver.code === value ? "✓" : ""}</span>
          </button>)}
        </div>
      </div>
    </div>, document.body)}
  </div>;
}

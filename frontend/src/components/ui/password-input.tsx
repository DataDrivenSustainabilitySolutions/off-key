import * as React from "react";
import { Eye, EyeOff } from "lucide-react";

import { Input } from "@/components/ui/input";
import { cn } from "@/lib/utils";
import "./password-input.css";

type PasswordInputProps = Omit<React.ComponentProps<"input">, "type" | "value"> & {
  value: string;
};

const MEASURE_LENGTH = 32;
const STAGGER_MS = 18;
const STAGGER_CAP_MS = 240;

interface Dot {
  key: number;
  delay: number;
  settled: boolean;
}

/**
 * Width of one mask glyph as the browser draws it in this input, or null when
 * the browser does not report it. The probe is a hidden password input with
 * placeholder characters, so the real value is never copied anywhere.
 */
function measureMaskWidth(input: HTMLInputElement): number | null {
  const style = getComputedStyle(input);
  const probe = document.createElement("input");
  probe.type = "password";
  probe.tabIndex = -1;
  probe.setAttribute("aria-hidden", "true");
  probe.value = "x".repeat(MEASURE_LENGTH);
  Object.assign(probe.style, {
    position: "absolute",
    visibility: "hidden",
    pointerEvents: "none",
    width: "0px",
    padding: "0px",
    border: "0px",
    font: style.font,
    letterSpacing: style.letterSpacing,
    fontKerning: style.fontKerning,
  });
  input.parentElement?.appendChild(probe);
  const width = probe.scrollWidth / MEASURE_LENGTH;
  probe.remove();
  return Number.isFinite(width) && width > 0 ? width : null;
}

interface Mask {
  value: string;
  dots: Dot[];
  nextKey: number;
}

function initialMask(value: string): Mask {
  return {
    value,
    dots: Array.from({ length: value.length }, (_, key) => ({ key, delay: 0, settled: true })),
    nextKey: value.length,
  };
}

/** Keys survive edits, so only the characters just typed or pasted mount anew. */
function nextMask({ value: previous, dots, nextKey }: Mask, current: string): Mask {
  let prefix = 0;
  const shortest = Math.min(previous.length, current.length);
  while (prefix < shortest && previous[prefix] === current[prefix]) prefix += 1;
  let suffix = 0;
  while (
    suffix < shortest - prefix &&
    previous[previous.length - 1 - suffix] === current[current.length - 1 - suffix]
  ) {
    suffix += 1;
  }
  const inserted = current.length - prefix - suffix;
  const fresh = Array.from({ length: inserted }, (_, index) => ({
    key: nextKey + index,
    delay: Math.min(index * STAGGER_MS, STAGGER_CAP_MS),
    settled: false,
  }));
  return {
    value: current,
    dots: [...dots.slice(0, prefix), ...fresh, ...dots.slice(previous.length - suffix)],
    nextKey: nextKey + inserted,
  };
}

/**
 * A native password field whose mask dots settle out of a soft blur as they are
 * typed, and whose show/hide toggle crossfades through a short blur. The input
 * stays a real `type="password"` field, so password managers, autofill and
 * screen readers work as usual; the drawn dots know only how many characters
 * there are. Reduced motion, forced colors and autofilled values keep the
 * browser's own dots.
 */
function PasswordInput({ value, className, disabled, ...props }: PasswordInputProps) {
  const inputRef = React.useRef<HTMLInputElement>(null);
  const trackRef = React.useRef<HTMLSpanElement>(null);
  const [revealed, setRevealed] = React.useState(false);
  const [toggled, setToggled] = React.useState(false);
  const [box, setBox] = React.useState<{ slot: number; left: number; right: number } | null>(null);
  const [mask, setMask] = React.useState(() => initialMask(value));
  if (mask.value !== value) setMask(nextMask(mask, value));

  const syncScroll = React.useCallback(() => {
    const input = inputRef.current;
    const track = trackRef.current;
    if (input && track) track.style.transform = `translateX(${-input.scrollLeft}px)`;
  }, []);

  React.useLayoutEffect(() => {
    const input = inputRef.current;
    if (!input) return;
    const measure = () => {
      const style = getComputedStyle(input);
      const slot = measureMaskWidth(input);
      setBox(
        slot === null
          ? null
          : {
              slot,
              left: parseFloat(style.borderLeftWidth) + parseFloat(style.paddingLeft),
              right: parseFloat(style.borderRightWidth) + parseFloat(style.paddingRight),
            },
      );
    };
    measure();
    const observer = new ResizeObserver(measure);
    observer.observe(input);
    void document.fonts?.ready.then(measure);
    return () => observer.disconnect();
  }, [revealed]);

  React.useLayoutEffect(syncScroll, [value, syncScroll]);

  React.useEffect(() => {
    const input = inputRef.current;
    if (!input) return;
    const onSelection = () => {
      if (document.activeElement === input) syncScroll();
    };
    input.addEventListener("scroll", syncScroll);
    document.addEventListener("selectionchange", onSelection);
    return () => {
      input.removeEventListener("scroll", syncScroll);
      document.removeEventListener("selectionchange", onSelection);
    };
  }, [syncScroll]);

  const toggle = () => {
    setRevealed((shown) => !shown);
    setToggled(true);
  };

  return (
    <div
      className="password-input"
      data-mask={box ? "dots" : "native"}
      data-revealed={revealed}
      data-toggled={toggled}
    >
      <Input
        {...props}
        ref={inputRef}
        type={revealed ? "text" : "password"}
        value={value}
        disabled={disabled}
        className={cn("password-input__field pr-12", className)}
      />
      {box && (
        <span
          className="password-input__dots"
          aria-hidden="true"
          style={{ left: box.left, right: box.right, "--slot": `${box.slot}px` } as React.CSSProperties}
        >
          <span ref={trackRef} className="password-input__track">
            {mask.dots.map((dot) => (
              <span
                key={dot.key}
                className="password-input__dot"
                data-settled={dot.settled || undefined}
                style={dot.delay ? { animationDelay: `${dot.delay}ms` } : undefined}
              />
            ))}
          </span>
        </span>
      )}
      <button
        type="button"
        className="absolute inset-y-0 right-0 flex w-11 items-center justify-center rounded-r-md text-muted-foreground outline-none transition-colors hover:text-foreground focus-visible:ring-2 focus-visible:ring-ring/25 disabled:pointer-events-none disabled:opacity-50"
        onClick={toggle}
        disabled={disabled}
        aria-label={revealed ? "Hide password" : "Show password"}
        aria-controls={props.id}
      >
        <span className="password-input__eye" key={String(revealed)}>
          {revealed ? <EyeOff size={18} /> : <Eye size={18} />}
        </span>
      </button>
    </div>
  );
}

export { PasswordInput };

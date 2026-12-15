import { useEffect, useRef, useState } from "react";
import { Button, Input } from "@/components/ui-kit";
import { registerCapabilityChoiceHandler, type CapabilityChoice, type CapabilityPromptInfo } from "@/lib/api";

/** Admin PIN or Request (3.1.113).
 * When the server says this activity needs a choice, ask: enter a Super Admin
 * PIN to run it now, or send it to Requests for approval. Nothing has run or
 * been queued until the person chooses.
 */
/** "sales.refund" -> "Activity: sales refund" so the person knows what the PIN is for. */
function actionLabel(action: string) {
  return "Activity: " + action.replace(/[._]+/g, " ").trim();
}

export function PinOrRequestPrompt() {
  const [info, setInfo] = useState<CapabilityPromptInfo | null>(null);
  const [pin, setPin] = useState("");
  const [pinUser, setPinUser] = useState("");
  const [usePin, setUsePin] = useState(false);
  const [missing, setMissing] = useState("");
  const resolver = useRef<((choice: CapabilityChoice | null) => void) | null>(null);

  useEffect(() => {
    registerCapabilityChoiceHandler((next) => new Promise((resolve) => {
      resolver.current?.(null);
      resolver.current = resolve;
      setPin("");
      setMissing("");
      setUsePin(Boolean(next.error) || Boolean(next.pinOnly));
      setInfo(next);
    }));
    return () => registerCapabilityChoiceHandler(null);
  }, []);

  function finish(choice: CapabilityChoice | null) {
    const done = resolver.current;
    resolver.current = null;
    setInfo(null);
    setPin("");
    done?.(choice);
  }

  if (!info) return null;
  return (
    <div className="fixed inset-0 z-[100] flex items-center justify-center bg-black/50 p-4" role="dialog" aria-modal="true" aria-label="Admin PIN or Request">
      <div className="w-full max-w-md space-y-3 rounded-2xl border border-border bg-card p-5 shadow-xl">
        <div className="text-[11px] font-bold uppercase tracking-wide text-text2">{info.pinOnly ? "Admin PIN" : "Admin PIN or Request"}</div>
        {info.action ? <p className="text-sm font-semibold text-text">{actionLabel(info.action)}</p> : null}
        <p className="text-sm text-text">{info.message}</p>
        {info.error ? <p className="rounded-lg bg-err/10 px-3 py-2 text-sm text-err">{info.error}</p> : null}
        {usePin ? (
          <form
            className="space-y-2"
            onSubmit={(e) => {
              e.preventDefault();
              // 3.1.116: say which part is missing instead of a generic "not accepted".
              if (!pinUser.trim()) return setMissing("Enter the Super Admin's username.");
              if (!pin.trim()) return setMissing("Enter that Super Admin's PIN.");
              setMissing("");
              finish({ pin: pin.trim(), pin_username: pinUser.trim() });
            }}
          >
            <Input value={pinUser} onChange={(e) => setPinUser(e.target.value)} placeholder="Super Admin username" aria-label="Super Admin username" autoComplete="off" />
            <Input type="password" value={pin} onChange={(e) => setPin(e.target.value)} placeholder="Super Admin PIN" aria-label="Super Admin PIN" autoComplete="off" autoFocus />
            {missing ? <p className="text-sm text-err" role="alert">{missing}</p> : null}
            <div className="flex flex-wrap justify-end gap-2">
              <Button type="button" variant="ghost" onClick={() => finish(null)}>Cancel</Button>
              {info.pinOnly ? null : (
                <Button type="button" variant="secondary" onClick={() => finish({ queue: true })}>Send to Requests</Button>
              )}
              <Button type="submit" variant="primary">Run now with PIN</Button>
            </div>
          </form>
        ) : (
          <div className="grid gap-2">
            <Button variant="primary" onClick={() => setUsePin(true)}>Enter Super Admin PIN</Button>
            <Button variant="secondary" onClick={() => finish({ queue: true })}>Send to Requests</Button>
            <Button variant="ghost" onClick={() => finish(null)}>Cancel</Button>
          </div>
        )}
        <p className="text-xs text-text2">
          {info.pinOnly
            ? "A Super Admin must enter their username and PIN. A wrong PIN is refused and nothing is recorded."
            : "A wrong PIN is refused and nothing is sent to Requests unless you choose Send to Requests."}
        </p>
      </div>
    </div>
  );
}

import { createContext, ReactNode, useContext, useEffect, useState } from "react";
import { FluentProvider, webDarkTheme, webLightTheme } from "@fluentui/react-components";

/** Light / dark switch. Starts from the Windows setting; the choice is kept in this browser only. */
export type ThemeChoice = "system" | "light" | "dark";
const KEY = "genie-theme";
const read = (): ThemeChoice => {
  try { const v = localStorage.getItem(KEY); return v === "light" || v === "dark" ? v : "system"; } catch { return "system"; }
};
const systemDark = () => typeof window !== "undefined" && window.matchMedia?.("(prefers-color-scheme: dark)").matches;

const Ctx = createContext<{ choice: ThemeChoice; dark: boolean; set: (c: ThemeChoice) => void }>({ choice: "system", dark: false, set: () => {} });
export const useTheme = () => useContext(Ctx);

export function ThemeRoot({ children }: { children: ReactNode }) {
  const [choice, setChoice] = useState<ThemeChoice>(read);
  const [sys, setSys] = useState<boolean>(systemDark);
  useEffect(() => {
    const m = window.matchMedia?.("(prefers-color-scheme: dark)");
    const on = () => setSys(m.matches);
    m?.addEventListener?.("change", on);
    return () => m?.removeEventListener?.("change", on);
  }, []);
  const dark = choice === "dark" || (choice === "system" && sys);
  useEffect(() => { document.documentElement.dataset.theme = dark ? "dark" : "light"; }, [dark]);
  const set = (c: ThemeChoice) => { setChoice(c); try { if (c === "system") localStorage.removeItem(KEY); else localStorage.setItem(KEY, c); } catch { /* private window */ } };
  return (
    <Ctx.Provider value={{ choice, dark, set }}>
      <FluentProvider theme={dark ? webDarkTheme : webLightTheme} style={{ height: "100%", background: "transparent" }}>{children}</FluentProvider>
    </Ctx.Provider>
  );
}

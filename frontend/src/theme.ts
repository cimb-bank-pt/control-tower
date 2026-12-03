import { type CSSVariablesResolver, createTheme, type MantineColorsTuple } from "@mantine/core";

// DevX doctrine tokens, as CSS variables so they follow the colour scheme.
// Light = paper/ink (the doctrine). Dark = the same restraint on a near-black
// page: one accent blue, hairline rules, no radius, no shadows.
// Values live in global.css for both schemes.
export const tokens = {
  ink: "var(--ct-ink)",
  ink2: "var(--ct-ink2)",
  muted: "var(--ct-muted)",
  muted2: "var(--ct-muted2)",
  rule: "var(--ct-rule)",
  rule2: "var(--ct-rule2)",
  paper: "var(--ct-paper)",
  paper2: "var(--ct-paper2)",
  paper3: "var(--ct-paper3)",
  accent: "var(--ct-accent)",
  accentSoft: "var(--ct-accent-soft)",
  warn: "var(--ct-warn)",
  ok: "var(--ct-ok)",
};

const accent: MantineColorsTuple = [
  "#E8F0FF", "#D0E0FF", "#A6C4FF", "#7AA7FF", "#548EFF",
  "#3B7EFF", "#1E6FFF", "#1A60DE", "#1552C0", "#0F44A1",
];
const ink: MantineColorsTuple = [
  "#F4F4F1", "#E5E5E5", "#CFCFCF", "#A8A8A8", "#8A8F96",
  "#5C6066", "#3A3A3A", "#1A1A1A", "#111111", "#0A0A0A",
];
const warn: MantineColorsTuple = [
  "#FBEAE8", "#F5D0CC", "#EBA59D", "#E0796D", "#D65648",
  "#CF4334", "#C0392B", "#A93125", "#912A20", "#7A231A",
];
const ok: MantineColorsTuple = [
  "#E3F4EC", "#C4E8D6", "#8FD3B2", "#58BD8C", "#2EA86D",
  "#14955C", "#0A7C53", "#086B48", "#065A3C", "#044930",
];
// Mantine's dark scheme: [0] text, [4] borders, [6] inputs/cards, [7] page.
const dark: MantineColorsTuple = [
  "#E4E5E7", "#C1C4C8", "#9BA0A7", "#6E737A", "#33373D",
  "#26292E", "#17191D", "#0E0F11", "#0A0B0D", "#060708",
];

export const theme = createTheme({
  primaryColor: "accent",
  primaryShade: { light: 6, dark: 4 },
  colors: { accent, ink, warn, ok, dark },
  black: "#0A0A0A",
  white: "#FFFFFF",
  defaultRadius: 0,
  radius: { xs: "0", sm: "0", md: "0", lg: "0", xl: "0" },
  shadows: { xs: "none", sm: "none", md: "none", lg: "none", xl: "none" },
  fontFamily: "'Inter Tight', system-ui, -apple-system, sans-serif",
  fontFamilyMonospace: "'JetBrains Mono', ui-monospace, monospace",
  headings: {
    fontFamily: "'Inter Tight', system-ui, sans-serif",
    fontWeight: "500",
  },
  spacing: { xs: "8px", sm: "12px", md: "16px", lg: "24px", xl: "32px" },
  components: {
    Button: { defaultProps: { radius: 0 } },
    Badge: {
      defaultProps: { radius: 0, variant: "outline" },
      styles: { root: { flexShrink: 0, overflow: "visible" }, label: { overflow: "visible" } },
    },
    Paper: { defaultProps: { radius: 0, shadow: "none", withBorder: true } },
    Modal: { defaultProps: { radius: 0, shadow: "none" } },
    Tabs: { defaultProps: { radius: 0 } },
    Accordion: { defaultProps: { radius: 0 } },
  },
});

export const tierColor: Record<string, string> = {
  tier_0: "ok",
  tier_1: "accent",
  tier_2: "warn",
};

// Mantine draws dark-scheme outline badges in shade 0 (near white). Use the
// doctrine's dark colours so status and risk stay readable at a glance.
export const cssResolver: CSSVariablesResolver = () => ({
  variables: {},
  light: {},
  dark: {
    "--mantine-color-ok-outline": "#35c48a",
    "--mantine-color-warn-outline": "#e5675a",
    "--mantine-color-accent-outline": "#5b95ff",
    "--mantine-color-ink-outline": "#9ba0a7",
  },
});

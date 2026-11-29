import { createContext, useContext, useLayoutEffect, useState } from 'react'
import type { ReactNode } from 'react'
import { ConfigProvider, theme } from 'antd'
import zhCN from 'antd/locale/zh_CN'

const lightPalette = {
  ink: '#1A1918',
  muted: '#6E6A63',
  canvas: '#FAF8F5',
  panel: '#FFFFFF',
  linen: '#F3F0EA',
  subtle: '#F7F4EE',
  line: '#E8E4DC',
  lineStrong: '#D9D1C4',
  accent: '#8C6B48',
  accentInk: '#755437',
  accentSoft: '#F1EAE0',
  selected: '#EAE1D4',
  actionHover: '#4B392B',
  success: '#42583A',
  successSoft: '#EAF0E4',
  warning: '#815621',
  warningSoft: '#F7EDDC',
  danger: '#A13B2E',
  dangerSoft: '#F8EAE6',
}

const darkPalette = {
  ink: '#e3e3e3',
  muted: '#9aa0a6',
  canvas: '#131314',
  panel: '#1e1f22',
  linen: '#1b1c1e',
  subtle: '#26272b',
  line: '#2c2e33',
  lineStrong: '#3d4047',
  accent: '#c9a77c',
  accentInk: '#e2c59f',
  accentSoft: '#282a2c',
  selected: '#353028',
  actionHover: '#f2d6b1',
  success: '#8bd199',
  successSoft: '#1d2b20',
  warning: '#e5b567',
  warningSoft: '#2d2518',
  danger: '#f2a597',
  dangerSoft: '#37221e',
}

export const THEME_STORAGE_KEY = 'fashion-qa.theme'

const ThemeContext = createContext({ isDark: false, toggleTheme: () => {} })
export const useTheme = () => useContext(ThemeContext)

export default function ThemeProvider({ children }: { children: ReactNode }) {
  const [isDark, setDark] = useState(() => {
    try { return localStorage.getItem(THEME_STORAGE_KEY) === 'dark' }
    catch { return false }
  })
  useLayoutEffect(() => {
    const mode = isDark ? 'dark' : 'light'
    document.documentElement.dataset.theme = mode
    try { localStorage.setItem(THEME_STORAGE_KEY, mode) }
    catch { /* The selected theme still applies when storage is unavailable. */ }
  }, [isDark])

  const palette = isDark ? darkPalette : lightPalette
  return <ThemeContext.Provider value={{ isDark, toggleTheme: () => setDark(current => !current) }}>
    <ConfigProvider
      locale={zhCN}
      theme={{
        algorithm: isDark ? theme.darkAlgorithm : theme.defaultAlgorithm,
        token: {
          ...(isDark ? { colorBgBase: palette.canvas, colorTextBase: palette.ink, colorBgElevated: palette.panel } : {}),
          colorPrimary: isDark ? '#896440' : palette.ink,
          colorPrimaryHover: isDark ? '#956f47' : palette.actionHover,
          colorInfo: palette.accent,
          colorInfoBg: palette.accentSoft,
          colorInfoText: palette.accentInk,
          colorSuccess: palette.success,
          colorSuccessBg: palette.successSoft,
          colorWarning: palette.warning,
          colorWarningBg: palette.warningSoft,
          colorError: palette.danger,
          colorErrorBg: palette.dangerSoft,
          colorText: palette.ink,
          colorTextSecondary: palette.muted,
          colorLink: palette.accentInk,
          colorLinkHover: palette.actionHover,
          colorBorder: palette.lineStrong,
          colorBorderSecondary: palette.line,
          colorBgLayout: palette.canvas,
          colorBgContainer: palette.panel,
          colorFillQuaternary: palette.linen,
          controlItemBgHover: palette.subtle,
          controlItemBgActive: palette.accentSoft,
          controlItemBgActiveHover: palette.selected,
          controlOutline: 'rgba(140, 107, 72, 0.2)',
          blue: palette.accentInk,
          cyan: palette.muted,
          green: palette.success,
          gold: palette.accentInk,
          orange: palette.warning,
          red: palette.danger,
          borderRadius: 8,
          borderRadiusLG: 12,
          fontSize: 14,
          controlHeight: 38,
          fontFamily: '-apple-system, BlinkMacSystemFont, "Segoe UI", "Microsoft YaHei", sans-serif',
          lineHeight: 1.65,
        },
        components: {
          Button: { controlHeight: 38, fontWeight: 500, primaryShadow: 'none', defaultShadow: 'none' },
          Card: { bodyPadding: 20, headerFontSize: 16 },
          Input: { activeShadow: '0 0 0 3px rgba(140, 107, 72, 0.16)' },
          Select: { optionSelectedBg: palette.accentSoft, optionSelectedColor: palette.ink },
          Collapse: { headerBg: palette.subtle, contentBg: palette.panel },
          Tag: { defaultBg: palette.linen },
          ...(isDark ? { Tabs: { itemSelectedColor: palette.accentInk, itemHoverColor: palette.accentInk, inkBarColor: palette.accent } } : {}),
          Drawer: { paddingLG: 20 },
        },
      }}
    >
      {children}
    </ConfigProvider>
  </ThemeContext.Provider>
}

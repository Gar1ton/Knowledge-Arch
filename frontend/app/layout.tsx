import type { Metadata } from "next";
import localFont from "next/font/local";
import { RootProvider } from "fumadocs-ui/provider/next";
// PT Sans 与 JetBrains Mono：随仓库自带，不在构建时下载（原因见 fonts.css 开头）。
import "./fonts/fonts.css";
import "./globals.css";

const bitcount = localFont({
  src: "./fonts/BitcountGridDouble_Cursive-Regular.ttf",
  variable: "--font-bitcount",
  weight: "400",
  display: "swap",
});

export const metadata: Metadata = {
  title: "Knowledge Arch",
  description: "Knowledge Arch: a local-first academic knowledge base",
};

/*
 * 防 FOUC：首帧前同步设置 html[data-theme]（与 next-themes 注入 .dark 同类机制）。
 * 旧主题名在这里只读换算，持久化迁移由 lib/theme.ts initColorTheme 完成；对照表与那里的 RENAMED 一致。
 * 兜底分支也必须设置属性——ds-tokens.css 的等特异性级联依赖「data-theme 恒存在」。
 */
const THEME_INIT_SCRIPT = `(function(){var d="graphite";try{
var m={graphite:d,mist:"mist",plum:"plum",nox:d,juno:d,augustus:d,selune:"mist",venus:"plum",folio:"plum"};
var t=localStorage.getItem("kr-theme")||localStorage.getItem("kr-palette");
document.documentElement.setAttribute("data-theme",Object.prototype.hasOwnProperty.call(m,t)?m[t]:d);
}catch(e){document.documentElement.setAttribute("data-theme",d);}})();`;

export default function RootLayout({
  children,
}: Readonly<{ children: React.ReactNode }>) {
  return (
    <html
      lang="en"
      suppressHydrationWarning
      className={bitcount.variable}
    >
      <body>
        <script dangerouslySetInnerHTML={{ __html: THEME_INIT_SCRIPT }} />
        {/* fumadocs-ui RootProvider: search disabled（我们用自定义检索页）; theme 使用 .dark class */}
        <RootProvider
          search={{ enabled: false }}
          theme={{
            attribute: "class",
            defaultTheme: "dark",
            enableSystem: true,
            disableTransitionOnChange: true,
          }}
        >
          {children}
        </RootProvider>
      </body>
    </html>
  );
}

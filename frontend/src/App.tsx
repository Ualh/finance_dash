import React from "react";
import { BrowserRouter, Routes, Route, NavLink } from "react-router";

import CryptoPage from "@/pages/CryptoPage";
import DashboardPage from "@/pages/DashboardPage";
import OverviewPage from "@/pages/OverviewPage";
import UpdatePage from "@/pages/UpdatePage";
import SettingsPage from "@/pages/SettingsPage";
import StocksPage from "@/pages/StocksPage";
import TradingPage from "@/pages/TradingPage";
import {
  ChartBarIcon,
  Cog6ToothIcon,
  HomeIcon,
  PencilSquareIcon,
} from "@heroicons/react/24/outline";
import {
  ChartBarIcon as ChartBarSolidIcon,
  Cog6ToothIcon as Cog6ToothSolidIcon,
  HomeIcon as HomeSolidIcon,
  PencilSquareIcon as PencilSquareSolidIcon,
} from "@heroicons/react/24/solid";
import { ThemeToggle } from "@/components/ThemeToggle";
import { TRADING_PAGE } from "@/lib/assetClasses";

const tabs = [
  { name: "Overview", to: "/", icon: HomeIcon, activeIcon: HomeSolidIcon },
  { name: "Net worth", to: "/net-worth", icon: ChartBarIcon, activeIcon: ChartBarSolidIcon },
  { name: "Update", to: "/update", icon: PencilSquareIcon, activeIcon: PencilSquareSolidIcon },
  { name: "Settings", to: "/settings", icon: Cog6ToothIcon, activeIcon: Cog6ToothSolidIcon },
];

type Tab = (typeof tabs)[number];

const TabIcon: React.FC<{ tab: Tab; isActive: boolean; className: string }> = ({ tab, isActive, className }) => {
  const Icon = isActive ? tab.activeIcon : tab.icon;
  return <Icon aria-hidden="true" className={className} />;
};

const desktopLinkClass = ({ isActive }: { isActive: boolean }) =>
  `flex items-center gap-2 rounded-md px-3 py-1.5 text-sm font-medium transition-colors ${
    isActive
      ? "bg-slate-100 text-brand-600 dark:bg-slate-800 dark:text-brand-400"
      : "text-slate-500 hover:text-slate-700 dark:text-slate-400 dark:hover:text-slate-200"
  }`;

const App: React.FC = () => {
  return (
    <BrowserRouter>
      <div className="flex min-h-screen flex-col bg-slate-50 text-slate-900 dark:bg-slate-950 dark:text-slate-100">
        <header className="sticky top-0 z-20 border-b border-slate-200 bg-white/70 backdrop-blur dark:border-slate-800 dark:bg-slate-900/70">
          <div className="flex h-14 items-center justify-between px-4">
            <h1 className="text-base font-semibold text-slate-800 dark:text-slate-100">Finance Dash</h1>
            <nav aria-label="Pages" className="hidden gap-1 md:flex">
              {tabs.map((tab) => (
                <NavLink key={tab.to} to={tab.to} end={tab.to === "/"} className={desktopLinkClass}>
                  {({ isActive }) => (
                    <>
                      <TabIcon tab={tab} isActive={isActive} className="h-5 w-5" />
                      {tab.name}
                    </>
                  )}
                </NavLink>
              ))}
            </nav>
            <ThemeToggle size="md" />
          </div>
        </header>
        <main className="flex-1 p-4 pb-20 md:p-8 md:pb-8">
          <Routes>
            <Route path="/" element={<OverviewPage />} />
            <Route path="/net-worth" element={<DashboardPage />} />
            <Route path="/crypto" element={<CryptoPage />} />
            <Route path="/stocks" element={<StocksPage />} />
            <Route path={TRADING_PAGE} element={<TradingPage />} />
            <Route path="/update" element={<UpdatePage />} />
            <Route path="/settings" element={<SettingsPage />} />
          </Routes>
        </main>
        <nav id="tab-bar" className="fixed bottom-0 left-0 right-0 z-20 border-t border-slate-200 bg-white/90 backdrop-blur dark:border-slate-800 dark:bg-slate-900/90 md:hidden">
          <div className="flex">
            {tabs.map((tab) => (
              <NavLink
                key={tab.to}
                to={tab.to}
                end={tab.to === "/"}
                className={({ isActive }) =>
                  `flex flex-1 flex-col items-center gap-0.5 py-2 text-xs font-medium transition-colors max-[374px]:text-[10px] ${
                    isActive
                      ? "text-brand-600 dark:text-brand-400"
                      : "text-slate-500 hover:text-slate-700 dark:text-slate-400 dark:hover:text-slate-200"
                  }`
                }
              >
                {({ isActive }) => (
                  <>
                    <TabIcon tab={tab} isActive={isActive} className="h-6 w-6" />
                    <span>{tab.name}</span>
                  </>
                )}
              </NavLink>
            ))}
          </div>
        </nav>
      </div>
    </BrowserRouter>
  );
};

export default App;

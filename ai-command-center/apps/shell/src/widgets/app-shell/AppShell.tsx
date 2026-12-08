'use client';

import { useApp } from '@/core/store';
import { CenterStage } from '../center-stage/CenterStage';
import { CommandPalette } from '../command-palette/CommandPalette';
import { AppDialogs } from '../dialogs/AppDialogs';
import { RightDrawer } from '../right-drawer/RightDrawer';
import { Sidebar } from '../sidebar/Sidebar';
import { SpaceRail } from '../space-rail/SpaceRail';
import { TopBar } from '../top-bar/TopBar';

/** Top bar / Discord-style rail / Arc-style sidebar / center stage / right drawer. */
export function AppShell() {
  const sidebarOpen = useApp((s) => s.sidebarOpen);
  const drawerOpen = useApp((s) => s.drawer.open);
  return (
    <div className="flex h-full flex-col" data-testid="app-shell">
      <TopBar />
      <div className="flex min-h-0 flex-1">
        <SpaceRail />
        {sidebarOpen ? <Sidebar /> : null}
        <CenterStage />
        {drawerOpen ? <RightDrawer /> : null}
      </div>
      <CommandPalette />
      <AppDialogs />
    </div>
  );
}

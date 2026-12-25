/* Entry point.
   Routes:
     /          → main workspace (Base Station UI — Dockview workspace, slice-4)
     /popout/:vizType?receiverId=...&config=... → single-visualization popout window
*/
import { render } from 'solid-js/web';
import { Router, Route } from '@solidjs/router';
import 'dockview-core/dist/styles/dockview.css';
import './styles/globals.css';

import { LoginGate } from './components/LoginGate';
import { MainRoute } from './routes/main';
import { PopoutRoute } from './routes/popout';
import { installDebugBeacon } from './lib/debugBeacon';
import { applyThemeSetting } from './lib/theme';
import { loadUserSettings } from './lib/userSettingsStore';

// Flight recorder: forward browser errors to the server debug buffer
// (GET /api/debug/logs?logger=client) so failures are diagnosable
// server-side instead of presenting as a silent black screen.
installDebugBeacon();

// Apply the persisted theme at boot (slice-71; previously the theme
// setting was stored but never applied anywhere).
void loadUserSettings().then((s) => {
  if (s) applyThemeSetting(s.display.theme);
});

const root = document.getElementById('root');
if (!root) throw new Error('#root not found');

// Prod serves the built frontend under /app/ (rest.py StaticFiles mount,
// Dockerfile builds with --base=/app/); dev serves at /. Without this,
// route "/" never matches location "/app/" and the page is blank.
const routerBase = (import.meta.env.BASE_URL || '/').replace(/\/+$/, '') || undefined;

render(
  () => (
    <LoginGate>
      <Router base={routerBase}>
        <Route path="/" component={MainRoute} />
        <Route path="/popout/:vizType" component={PopoutRoute} />
      </Router>
    </LoginGate>
  ),
  root,
);

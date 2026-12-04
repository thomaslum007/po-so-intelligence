import type { ReactNode } from "react";
import { ExportsPage, TemplatePage } from "./Exports";
import { RunPage } from "./Learning";
import { MasterPage, MasterVersionPage } from "./MasterData";
import { AuditPage, CustomerPage, Customers, ProfileEditor } from "./Profiles";

// Phase 2 admin routes. Returns null when the route belongs to the document pages.
export default function MasterDataRoutes(route: string): ReactNode | null {
  let m: RegExpMatchArray | null;
  if (route === "#/customers") return <Customers />;
  if ((m = route.match(/^#\/customers\/([^/]+)$/))) return <CustomerPage key={m[1]} code={decodeURIComponent(m[1])} />;
  if ((m = route.match(/^#\/profiles\/(\d+)$/))) return <ProfileEditor key={m[1]} id={Number(m[1])} />;
  if (route === "#/master") return <MasterPage />;
  if ((m = route.match(/^#\/master\/(\d+)$/))) return <MasterVersionPage key={m[1]} id={Number(m[1])} />;
  if (route === "#/audit") return <AuditPage />;
  if ((m = route.match(/^#\/regression-runs\/(\d+)$/))) return <RunPage key={m[1]} id={Number(m[1])} />;
  if (route === "#/exports") return <ExportsPage />;
  if (route === "#/exports/templates/new") return <TemplatePage key="new" id={null} />;
  if ((m = route.match(/^#\/exports\/templates\/(\d+)$/))) return <TemplatePage key={m[1]} id={Number(m[1])} />;
  return null;
}

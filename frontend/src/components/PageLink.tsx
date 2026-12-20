import { Link } from "react-router-dom";
import { ALL_ITEMS } from "./modules";
import { canSee, currentRole } from "./roles";

/** A link to an existing page, shown only if the signed-in role may open it (UX-32 next steps). */
export function PageLink({ page, children }: { page: string; children?: string }) {
  const role = currentRole();
  const item = ALL_ITEMS.find((i) => i.id === page);
  return role && item && canSee(role, page) ? <Link to={item.to}>{children || item.label}</Link> : null;
}

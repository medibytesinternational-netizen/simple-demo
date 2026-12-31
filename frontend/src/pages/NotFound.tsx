import { Link, useNavigate } from "react-router-dom";
import { Icon } from "../components/icons";
import { ROLES, currentRole } from "../components/roles";

/**
 * 404 for a URL the app has no page for (or a known page with a tab that does not exist). Shown only to a signed-in
 * user (App renders the sign-in page first) and outside the shell, so no page content or sidebar is rendered.
 * A page the role may not open is not a 404: the shell's "Not available" panel answers that.
 */
export function NotFoundPage() {
  const navigate = useNavigate();
  // The role is the one the server's session reported at sign-in (roles.ts), never the URL or stored state.
  const role = currentRole();
  const home = role ? ROLES[role].home : "/";
  // React Router numbers this tab's history entries; 0 means the 404 was the first page opened here.
  const canGoBack = ((window.history.state as { idx?: number } | null)?.idx ?? 0) > 0;

  return (
    <main id="main-content" className="nf-page">
      <section className="nf-card" aria-labelledby="nf-title">
        <div className="nf-art" aria-hidden="true">
          <span className="nf-digit">4</span>
          <svg className="nf-badge" viewBox="0 0 120 120" role="presentation">
            <circle cx="60" cy="60" r="54" className="nf-badge-ring" />
            <circle cx="60" cy="60" r="42" className="nf-badge-fill" />
            <path d="M52 36h16v16h16v16H68v16H52V68H36V52h16z" className="nf-badge-cross" />
          </svg>
          <span className="nf-digit">4</span>
        </div>
        <p className="nf-code">Error 404</p>
        <h1 id="nf-title" className="nf-title">Oops! Page Not Found</h1>
        <p className="nf-text">The page you&apos;re looking for doesn&apos;t exist, has been moved, or is unavailable.</p>
        <div className="nf-actions">
          <Link to={home} replace className="btn btn-primary btn-lg">
            <Icon name="overview" size={18} /> Back to Dashboard
          </Link>
          <button type="button" className="btn btn-lg" onClick={() => (canGoBack ? navigate(-1) : navigate(home, { replace: true }))}>
            <Icon name="back" size={18} /> Go Back
          </button>
        </div>
      </section>
    </main>
  );
}

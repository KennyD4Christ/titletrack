import { Link } from "react-router-dom";
import { useAuth } from "../context/AuthContext.jsx";
import { can } from "../utils/permissions.js";

export default function SalesHome() {
  const { user } = useAuth();
  return (
    <div className="stack">
      {can(user, "view_sales") ? (
        <div className="card">
          <h2>Sales desk</h2>
          <p className="muted">Add a sale, record a payment, or look up what a buyer has paid and what is still owed.</p>
          <Link to="/sales" className="btn btn-primary">Open the Sales desk</Link>
        </div>
      ) : null}
      <div className="card">
        <h2>Find a buyer's document status</h2>
        <p className="muted">Search by buyer name, plot or unit to see exactly where each document stands.</p>
        <Link to="/obligations" className="btn btn-primary">Search obligations</Link>
      </div>
    </div>
  );
}

import hashlib
from html import escape as html_escape
import json
import os
from datetime import date, timedelta

import pandas as pd
import plotly.express as px
import requests
import streamlit as st
from api_config import resolve_expense_api_base_url
from csv_export import safe_csv_bytes
from transaction_explanations import format_categorization_explanation

# ---------------------------------------------------
# PAGE CONFIG (MUST BE FIRST)
# ---------------------------------------------------
st.set_page_config(
    page_title="Expense Intelligence Platform",
    page_icon="💰",
    layout="wide",
    initial_sidebar_state="expanded",
)

try:
    _secret_api_url = st.secrets.get("EXPENSE_API_BASE_URL", None)
    _secret_deployment_env = st.secrets.get("EXPENSE_DEPLOYMENT_ENV", None)
except Exception:
    _secret_api_url = None
    _secret_deployment_env = None

_deployment_environment = os.getenv("EXPENSE_DEPLOYMENT_ENV")
if not (_deployment_environment and _deployment_environment.strip()):
    _deployment_environment = _secret_deployment_env or "development"

BASE_URL = resolve_expense_api_base_url(
    environment_url=os.getenv("EXPENSE_API_BASE_URL"),
    secret_url=_secret_api_url,
    deployment_environment=_deployment_environment,
)
REQUEST_TIMEOUT = 30

# ---------------------------------------------------
# INTERIM-REVIEW VISUAL THEME (ADAPTED FOR DEV)
# ---------------------------------------------------
st.markdown(
    """
<style>
    :root {
        --page-bg: #F1F5F4;
        --surface: #FFFFFF;
        --border: #D6E0E3;
        --text: #172B4D;
        --muted: #64748B;
        --accent: #0F766E;
        --accent-soft: #E6F4F1;
    }
    html, body, [class*="css"] {
        font-family: Inter, ui-sans-serif, system-ui, -apple-system, BlinkMacSystemFont, "Segoe UI", sans-serif;
    }
    [data-testid="stAppViewContainer"] { background: var(--page-bg); color: var(--text); }
    header[data-testid="stHeader"] { background: transparent; }
    footer { display: none; }
    .main .block-container { max-width: 1440px; padding-top: 1rem; padding-bottom: 1.75rem; }
    h1, h2, h3, h4 { color: var(--text); letter-spacing: -0.02em; }
    .brand-mark { color: var(--accent); font-size: 12px; font-weight: 750; letter-spacing: .08em; text-transform: uppercase; }
    .topbar-crumb { color: var(--text); padding-top: 0.35rem; font-size: 0.95rem; }
    .login-title { color: var(--accent); font-size: 30px; font-weight: 750; text-align: center; margin-bottom: 24px; }
    .auth-hero {
        min-height: 510px;
        box-sizing: border-box;
        display: flex;
        flex-direction: column;
        justify-content: space-between;
        gap: 28px;
        padding: clamp(24px, 4vw, 48px);
        border: 1px solid var(--border);
        border-radius: 22px;
        background: radial-gradient(circle at 82% 22%, rgba(15,118,110,.14), transparent 34%), linear-gradient(145deg, #F7FBFA, #E6F2EF);
        color: var(--text);
    }
    .auth-brand { display: flex; align-items: center; gap: 12px; font-weight: 700; color: var(--text); }
    .auth-mark { display: inline-grid; place-items: center; width: 38px; height: 38px; border-radius: 11px; color: #FFFFFF; background: var(--accent); }
    .auth-eyebrow { color: var(--accent); font-size: 12px; font-weight: 700; letter-spacing: .08em; text-transform: uppercase; }
    .auth-hero h2 { max-width: 520px; margin: 10px 0; font-size: clamp(28px, 3.2vw, 42px); line-height: 1.12; color: var(--text); }
    .auth-hero p { max-width: 470px; color: var(--muted); line-height: 1.6; }
    .auth-visual { min-height: 105px; display: flex; align-items: center; gap: 12px; }
    .auth-visual-bar { height: 14px; border-radius: 99px; background: var(--accent); opacity: .82; }
    .auth-visual-bar:first-child { width: 46%; }
    .auth-visual-bar:last-child { width: 27%; background: #8CBDB6; }
    .overview-welcome {
        display: flex;
        align-items: center;
        justify-content: space-between;
        gap: 20px;
        margin: 8px 0 18px;
        padding: 22px 28px;
        border: 1px solid var(--border);
        border-radius: 18px;
        background: radial-gradient(ellipse at 92% 15%, rgba(15,118,110,.12), transparent 35%), var(--surface);
    }
    .overview-welcome h2 { margin: 0 0 6px; font-size: clamp(22px, 2.4vw, 32px); color: var(--text); }
    .overview-welcome p { margin: 0; color: var(--muted); }
    @media (max-width: 700px) {
        .auth-hero { min-height: 340px; }
        .overview-welcome { align-items: flex-start; flex-direction: column; padding: 20px; }
    }
    [data-testid="stSidebar"] { background: var(--surface); border-right: 1px solid var(--border); }
    [data-testid="stRadio"] label { border-radius: 9px; padding: .25rem .45rem; transition: background-color 120ms ease; }
    [data-testid="stRadio"] label:hover { background: var(--accent-soft); }
    [data-testid="stRadio"] label:has(input:checked) { background: var(--accent-soft); color: var(--accent); font-weight: 650; }
    [data-testid="stMetric"] {
        min-height: 112px;
        background: var(--surface);
        border: 1px solid #CBD9DE;
        border-top: 3px solid var(--accent);
        border-radius: 14px;
        padding: 16px 18px;
        box-shadow: 0 2px 8px rgba(23,43,77,.06);
    }
    [data-testid="stMetricLabel"] { color: var(--muted); }
    [data-testid="stMetricValue"] {
        color: var(--text);
        font-size: clamp(1.1rem, 1.7vw, 1.65rem);
        font-weight: 700;
        white-space: normal;
        overflow-wrap: anywhere;
    }
    div[data-testid="stLayoutWrapper"]:has([data-testid="stMetric"]) + div[data-testid="stLayoutWrapper"]:has([data-testid="stMetric"]) [data-testid="stHorizontalBlock"] > div:nth-child(1) [data-testid="stMetric"] { border-top-color: #2563EB; }
    div[data-testid="stLayoutWrapper"]:has([data-testid="stMetric"]) + div[data-testid="stLayoutWrapper"]:has([data-testid="stMetric"]) [data-testid="stHorizontalBlock"] > div:nth-child(2) [data-testid="stMetric"] { border-top-color: #7C3AED; }
    [data-testid="stHorizontalBlock"]:has([data-testid="stMetric"]) > div:nth-child(1) [data-testid="stMetric"] { border-top-color: #0F766E; }
    [data-testid="stHorizontalBlock"]:has([data-testid="stMetric"]) > div:nth-child(2) [data-testid="stMetric"] { border-top-color: #C2410C; }
    [data-testid="stHorizontalBlock"]:has([data-testid="stMetric"]) > div:nth-child(3) [data-testid="stMetric"] { border-top-color: #2563EB; }
    [data-testid="stHorizontalBlock"]:has([data-testid="stMetric"]) > div:nth-child(4) [data-testid="stMetric"] { border-top-color: #7C3AED; }
    [data-testid="stDataFrame"], [data-testid="stTable"] {
        background: var(--surface);
        border: 1px solid #C8D8DC;
        border-radius: 12px;
        overflow: hidden;
        box-shadow: 0 2px 7px rgba(23,43,77,.045);
    }
    [data-testid="stPlotlyChart"] {
        background: var(--surface);
        border: 1px solid #D0DDE0;
        border-radius: 14px;
        padding: 8px;
        overflow: hidden;
        box-shadow: 0 2px 7px rgba(23,43,77,.04);
    }
    [data-testid="stCheckbox"] label[data-baseweb="checkbox"]:not(:has(input:checked)) > span:first-of-type {
        border: 1.5px solid #94A3B8 !important;
        background-color: var(--surface) !important;
    }
    [data-testid="stVerticalBlockBorderWrapper"], [data-testid="stForm"], [data-testid="stExpander"] {
        background: var(--surface);
        border: 1px solid #D0DDE0 !important;
        border-radius: 14px;
        box-shadow: 0 2px 7px rgba(23,43,77,.04);
    }
    [data-testid="stTabs"] [data-baseweb="tab-list"] {
        display: grid;
        grid-template-columns: repeat(2, minmax(0, 1fr));
        background: #E9F0EF;
        border: 1px solid #D2DEDF;
        border-radius: 11px;
        padding: 4px;
        gap: 4px;
    }
    [data-testid="stTabs"] button[data-baseweb="tab"] {
        width: 100%;
        justify-content: center;
        border: 1px solid transparent;
        border-radius: 8px;
        color: var(--muted);
        font-weight: 650;
    }
    [data-testid="stTabs"] button[data-baseweb="tab"][aria-selected="true"] {
        background: var(--surface);
        border-color: #C9D9DE;
        color: var(--accent);
        box-shadow: 0 1px 4px rgba(23,43,77,.06);
    }
    [data-testid="stAlert"] {
        border: 1px solid #D2DEE1;
        border-radius: 10px;
        box-shadow: 0 1px 4px rgba(23,43,77,.035);
    }
    .st-key-settings_delete_controls [data-testid="stAlert"]:has([data-testid="stAlertContentWarning"]),
    .st-key-settings_delete_controls [data-testid="stAlert"]:has([data-testid="stAlertContentWarning"]) * {
        color: #78350F !important;
        opacity: 1 !important;
    }
    .st-key-settings_delete_controls [data-testid="stAlert"]:has([data-testid="stAlertContentWarning"]) [data-testid="stAlertContainer"],
    .st-key-settings_delete_controls [data-testid="stAlert"]:has([data-testid="stAlertContentWarning"]) > div {
        background-color: #FEF3C7 !important;
        border-color: #D97706 !important;
    }
    .st-key-settings_delete_controls [data-testid="stAlert"]:has([data-testid="stAlertContentError"]),
    .st-key-settings_delete_controls [data-testid="stAlert"]:has([data-testid="stAlertContentError"]) * {
        color: #7F1D1D !important;
        opacity: 1 !important;
    }
    .st-key-settings_delete_controls [data-testid="stAlert"]:has([data-testid="stAlertContentError"]) [data-testid="stAlertContainer"],
    .st-key-settings_delete_controls [data-testid="stAlert"]:has([data-testid="stAlertContentError"]) > div {
        background-color: #FEE2E2 !important;
        border-color: #DC2626 !important;
    }
    [data-baseweb="input"] > div, [data-baseweb="select"] > div {
        background: var(--surface);
        border-color: #C8D6DB !important;
        border-radius: 9px;
    }
    [data-baseweb="input"] > div:focus-within, [data-baseweb="select"] > div:focus-within {
        border-color: var(--accent) !important;
        box-shadow: 0 0 0 2px rgba(15,118,110,.14);
    }
    .stButton button, [data-testid="stDownloadButton"] button {
        border-radius: 9px;
        border: 1px solid var(--accent);
        background: var(--accent);
        color: #FFFFFF;
        font-weight: 650;
        padding: 10px 14px;
        box-shadow: none;
        transition: background-color 120ms ease;
    }
    .stButton button:hover, [data-testid="stDownloadButton"] button:hover {
        background: #115E59;
        border-color: #115E59;
        color: #FFFFFF;
        box-shadow: none;
        transform: none;
    }
    .stButton button:disabled, [data-testid="stDownloadButton"] button:disabled {
        background: #E2E8F0;
        border-color: #CBD5E1;
        color: #64748B;
        cursor: not-allowed;
        opacity: 0.9;
    }
    .stButton button:focus-visible, [data-testid="stDownloadButton"] button:focus-visible {
        outline: 3px solid #5EEAD4;
        outline-offset: 2px;
    }
    [data-testid="stFileUploader"] {
        border: 1px dashed #8BBAB4;
        border-radius: 12px;
        background: var(--surface);
        padding: 14px 16px;
    }
    [data-testid="stFileUploader"] > label {
        margin-bottom: 8px;
    }
    .page-caption { color: var(--muted); margin-top: -.45rem; }
</style>
""",
    unsafe_allow_html=True,
)


# ---------------------------------------------------
# HELPER FUNCTIONS
# ---------------------------------------------------
def safe_number(value):
    try:
        return float(value or 0)
    except Exception:
        return 0


def response_detail(response, fallback):
    try:
        return response.json().get("detail", fallback)
    except Exception:
        return fallback


def auth_headers():
    token = st.session_state.get("access_token")
    return {"Authorization": f"Bearer {token}"} if token else {}


def safe_get(endpoint, default, params=None):
    try:
        response = requests.get(
            f"{BASE_URL}/{endpoint}",
            params=params,
            headers=auth_headers(),
            timeout=REQUEST_TIMEOUT,
        )
        if response.status_code == 200:
            return response.json()
        if response.status_code == 401:
            handle_unauthorized(response)

        st.error(f"Error loading {endpoint}: {response_detail(response, response.text)}")
        return default
    except Exception as exc:
        st.error(f"Connection error: {exc}")
        return default


def post_json(endpoint, payload):
    return requests.post(
        f"{BASE_URL}/{endpoint}",
        json=payload,
        timeout=REQUEST_TIMEOUT,
    )


STATEMENT_SESSION_KEYS = (
    "processed_upload_key",
    "upload_notice",
    "statement_preview",
    "statement_preview_key",
    "statement_review_payload",
    "statement_reviewed_signature",
    "statement_import_mode",
)
STATEMENT_WIDGET_PREFIXES = (
    "preview_statement_",
    "invalid_rows_",
    "duplicate_rows_",
    "revalidate_statement_",
    "confirm_inr_",
    "confirm_replace_",
    "confirm_exclusions_",
    "import_statement_",
    "coverage_start_",
    "coverage_end_",
    "zero_cov_",
)
CATEGORIZATION_WIDGET_PREFIXES = (
    "manual_category_",
    "remember_merchant_",
    "apply_matching_",
    "save_category_",
    "merchant_rule_category_",
    "merchant_rule_save_",
    "merchant_rule_confirm_delete_",
    "merchant_rule_delete_",
    "transaction_explanation_row_",
)


def clear_statement_widget_keys():
    for widget_key in list(st.session_state.keys()):
        if isinstance(widget_key, str) and widget_key.startswith(STATEMENT_WIDGET_PREFIXES):
            del st.session_state[widget_key]


def clear_categorization_widget_keys():
    for widget_key in list(st.session_state.keys()):
        if isinstance(widget_key, str) and widget_key.startswith(CATEGORIZATION_WIDGET_PREFIXES):
            del st.session_state[widget_key]


def clear_statement_state(*, include_notices=True, include_mode=True):
    keys = (
        "statement_preview",
        "statement_preview_key",
        "statement_review_payload",
        "statement_reviewed_signature",
    )
    for key in keys:
        st.session_state[key] = None
    st.session_state["statement_confirm_inr"] = False
    if include_notices:
        st.session_state.processed_upload_key = None
        st.session_state.upload_notice = None
    if include_mode:
        st.session_state.pop("statement_import_mode", None)
    clear_statement_widget_keys()


def reset_session():
    st.session_state.logged_in = False
    st.session_state.user_id = None
    st.session_state.user_name = None
    st.session_state.access_token = None
    st.session_state.action_notice = None
    st.session_state.logout_warning = None
    st.session_state.password_reset_token = None
    st.session_state.current_role = None
    st.session_state.role_access_token = None
    st.session_state.current_user_profile = None
    st.session_state.filtered_export_csv = None
    st.session_state.filtered_export_filter_signature = None
    st.session_state._active_statement_user_id = None
    st.session_state.active_research_page = False
    st.session_state.last_workspace_page = None
    st.session_state.pop("_pending_workspace_page", None)
    clear_statement_state()
    clear_categorization_widget_keys()


def handle_unauthorized(response):
    if response.status_code != 401:
        return False
    reset_session()
    st.session_state.logout_warning = "Your session is no longer valid. Please sign in again."
    st.rerun()
    return True


def clear_dashboard_widget_state():
    for widget_key in (
        "statement_upload",
        "confirm_replace_import",
        "statement_import_mode",
        "transaction_search",
        "transaction_category",
        "transaction_date_from",
        "transaction_date_to",
        "transaction_page",
        "confirm_txn",
        "confirm_acct",
        "delete_account_password",
    ):
        if widget_key in st.session_state:
            del st.session_state[widget_key]
    clear_statement_state()
    clear_categorization_widget_keys()


# ---------------------------------------------------
# SESSION STATE
# ---------------------------------------------------
if "logged_in" not in st.session_state:
    st.session_state.logged_in = False
if "user_id" not in st.session_state:
    st.session_state.user_id = None
if "user_name" not in st.session_state:
    st.session_state.user_name = None
if "access_token" not in st.session_state:
    st.session_state.access_token = None
if "processed_upload_key" not in st.session_state:
    st.session_state.processed_upload_key = None
if "upload_notice" not in st.session_state:
    st.session_state.upload_notice = None
if "statement_preview" not in st.session_state:
    st.session_state.statement_preview = None
if "statement_preview_key" not in st.session_state:
    st.session_state.statement_preview_key = None
if "statement_review_payload" not in st.session_state:
    st.session_state.statement_review_payload = None
if "statement_reviewed_signature" not in st.session_state:
    st.session_state.statement_reviewed_signature = None
if "statement_confirm_inr" not in st.session_state:
    st.session_state.statement_confirm_inr = False
if "_active_statement_user_id" not in st.session_state:
    st.session_state._active_statement_user_id = None
if "action_notice" not in st.session_state:
    st.session_state.action_notice = None
if "logout_warning" not in st.session_state:
    st.session_state.logout_warning = None
if "password_reset_token" not in st.session_state:
    st.session_state.password_reset_token = None
if "current_role" not in st.session_state:
    st.session_state.current_role = None
if "role_access_token" not in st.session_state:
    st.session_state.role_access_token = None
if "current_user_profile" not in st.session_state:
    st.session_state.current_user_profile = None
if "active_research_page" not in st.session_state:
    st.session_state.active_research_page = False
if "last_workspace_page" not in st.session_state:
    st.session_state.last_workspace_page = None
if st.session_state.pop("_clear_dashboard_widget_state", False):
    clear_dashboard_widget_state()

# ---------------------------------------------------
# PASSWORD RESET LINK
# ---------------------------------------------------
reset_token_from_url = st.query_params.get("reset_token")
if reset_token_from_url:
    st.session_state.password_reset_token = reset_token_from_url
    del st.query_params["reset_token"]

reset_token = st.session_state.password_reset_token
if reset_token:
    st.title("Reset your password")
    with st.form("reset_password_form"):
        new_password = st.text_input("New password", type="password", key="reset_new_password")
        confirm_password = st.text_input("Confirm new password", type="password", key="reset_confirm_password")
        submitted = st.form_submit_button("Reset password", type="primary")

    if submitted:
        if len(new_password) < 8:
            st.error("Password must be at least 8 characters long.")
        elif new_password != confirm_password:
            st.error("The passwords do not match.")
        else:
            try:
                response = post_json(
                    "reset-password",
                    {"token": reset_token, "new_password": new_password},
                )
                if response.status_code == 200:
                    st.session_state.password_reset_token = None
                    st.success("Password reset successfully. You can now sign in.")
                else:
                    st.error(response_detail(response, "Password reset failed."))
            except Exception:
                st.error("Could not reach the password reset service. Please try again.")
    st.stop()

# ---------------------------------------------------
# LOGIN / SIGNUP
# ---------------------------------------------------
if not st.session_state.logged_in:
    auth_intro, auth_panel = st.columns([1.05, 1], gap="large")
    with auth_intro:
        st.markdown(
            """
            <div class="auth-hero">
              <div class="auth-brand"><span class="auth-mark">EI</span><span>Expense Intelligence</span></div>
              <div>
                <div class="auth-eyebrow">Personal finance workspace</div>
                <h2>Your money, clearly organized.</h2>
                <p>Review transactions, understand spending patterns, and keep your statement history in one private workspace.</p>
              </div>
              <div class="auth-visual" aria-hidden="true"><span class="auth-visual-bar"></span><span class="auth-visual-bar"></span></div>
              <p>Imported values are never converted. Currency is unknown unless confirmed on your account or stated in the source statement.</p>
            </div>
            """,
            unsafe_allow_html=True,
        )
    with auth_panel:
        if st.session_state.logout_warning:
            st.warning(st.session_state.logout_warning)
            st.session_state.logout_warning = None

        st.markdown(
            '<div class="login-title">Your account</div>',
            unsafe_allow_html=True,
        )

        auth_tab1, auth_tab2 = st.tabs(["Sign in", "Create account"])

        with auth_tab1:
            st.markdown("#### Welcome back")
            st.caption("Sign in to view your transactions and spending insights.")
            email = st.text_input(
                "Email",
                placeholder="you@example.com",
                key="login_email",
            )
            password = st.text_input(
                "Password",
                type="password",
                placeholder="Enter your password",
                key="login_password",
            )
            if st.button("Sign In", key="login_btn", use_container_width=True):
                if not email.strip() or not password:
                    st.error("Enter both email and password.")
                    st.stop()

                try:
                    response = post_json(
                        "login",
                        {"email": email.strip(), "password": password},
                    )
                except requests.RequestException:
                    st.error("Could not reach the sign-in service. Please make sure the API is running and try again.")
                    st.stop()
                if response.status_code == 200:
                    data = response.json()
                    st.session_state.logged_in = True
                    st.session_state.user_id = data["user_id"]
                    st.session_state.user_name = data["name"]
                    st.session_state.access_token = data["access_token"]
                    st.session_state.current_role = None
                    st.session_state.role_access_token = None
                    st.session_state.current_user_profile = None
                    st.session_state.logout_warning = None
                    clear_dashboard_widget_state()
                    st.success("Login successful!")
                    st.rerun()
                else:
                    st.error(response_detail(response, "Login failed"))

            with st.expander("Forgot your password?"):
                with st.form("forgot_password_form"):
                    reset_email = st.text_input(
                        "Account email",
                        placeholder="you@example.com",
                        key="forgot_password_email",
                    )
                    send_reset = st.form_submit_button("Send reset link")
                if send_reset:
                    if not reset_email.strip():
                        st.error("Enter your account email.")
                    else:
                        try:
                            response = post_json(
                                "forgot-password",
                                {"email": reset_email.strip()},
                            )
                            if response.status_code == 200:
                                st.success(response.json().get("message", "If an account exists, a reset link will be sent."))
                            else:
                                st.error(response_detail(response, "Could not request a reset link."))
                        except Exception:
                            st.error("Could not reach the password reset service. Please try again.")

        with auth_tab2:
            st.markdown("#### Create your account")
            st.caption("Register to manage your personal expense history.")
            name = st.text_input(
                "Full Name",
                placeholder="John Doe",
                key="signup_name",
            )
            signup_email = st.text_input(
                "Email",
                placeholder="you@example.com",
                key="signup_email",
            )
            signup_password = st.text_input(
                "Password",
                type="password",
                placeholder="Min. 6 characters",
                key="signup_password",
            )
            if st.button("Create Account", key="signup_btn", use_container_width=True):
                if not name.strip() or not signup_email.strip() or len(signup_password) < 6:
                    st.error("Enter a name, valid email, and password with at least 6 characters.")
                    st.stop()

                try:
                    response = post_json(
                        "signup",
                        {
                            "name": name.strip(),
                            "email": signup_email.strip(),
                            "password": signup_password,
                        },
                    )
                except requests.RequestException:
                    st.error("Could not reach the registration service. Please make sure the API is running and try again.")
                    st.stop()
                if response.status_code == 200:
                    st.success("Account created! Please sign in.")
                else:
                    st.error(response_detail(response, "Signup failed"))
    st.stop()

# Resolve authorization state from the API whenever the access token changes.
if st.session_state.role_access_token != st.session_state.access_token:
    try:
        profile_response = requests.get(
            f"{BASE_URL}/me",
            headers=auth_headers(),
            timeout=REQUEST_TIMEOUT,
        )
    except Exception:
        st.error("Could not verify your account profile. Please retry when the API is available.")
        st.stop()

    if profile_response.status_code == 401:
        reset_session()
        st.session_state.logout_warning = "Your session is no longer valid. Please sign in again."
        st.rerun()
    if profile_response.status_code != 200:
        st.error(response_detail(profile_response, "Your account profile could not be verified."))
        st.stop()

    profile = profile_response.json()
    if profile.get("role") not in {"user", "admin"} or profile.get("is_active") is not True:
        reset_session()
        st.session_state.logout_warning = "Your account profile is not active. Please sign in again."
        st.rerun()
    st.session_state.current_user_profile = profile
    st.session_state.current_role = profile["role"]
    st.session_state.role_access_token = st.session_state.access_token
    st.session_state.user_name = profile.get("name") or st.session_state.user_name
    if profile.get("id") is not None:
        st.session_state.user_id = profile["id"]

if st.session_state.get("_active_statement_user_id") != st.session_state.user_id:
    clear_statement_state()
    clear_categorization_widget_keys()
    st.session_state.filtered_export_csv = None
    st.session_state.filtered_export_filter_signature = None
    st.session_state.active_research_page = False
    st.session_state.last_workspace_page = None
    st.session_state.pop("_pending_workspace_page", None)
    st.session_state._active_statement_user_id = st.session_state.user_id

# ---------------------------------------------------
# PRIMARY NAVIGATION AND DATA
# ---------------------------------------------------
def navigate_workspace(target_page):
    # Streamlit callbacks run before the keyed navigation widget is recreated.
    st.session_state.workspace_page = target_page
    st.session_state.active_research_page = False


with st.sidebar:
    st.markdown("<div class='brand-mark'>💠 &nbsp; Expense Intelligence</div>", unsafe_allow_html=True)
    st.caption("Personal finance workspace")
    st.markdown("---")
    navigation = ["Overview", "Transactions", "Forecast & Alerts", "Import Statements", "Settings"]
    if st.session_state.current_role == "admin":
        navigation.append("Admin Portal")
    if st.session_state.get("workspace_page") == "Admin Portal" and st.session_state.current_role != "admin":
        del st.session_state["workspace_page"]
    pending_page = st.session_state.pop("_pending_workspace_page", None)
    if pending_page in navigation:
        st.session_state["workspace_page"] = pending_page
        st.session_state.active_research_page = False
        st.session_state.last_workspace_page = pending_page
    selected_page = st.radio(
        "Workspace",
        navigation,
        key="workspace_page",
        label_visibility="collapsed",
    )
    if st.session_state.get("last_workspace_page") != selected_page:
        st.session_state.active_research_page = False
    st.session_state.last_workspace_page = selected_page
    with st.expander("Academic research", expanded=False):
        st.caption("Synthetic research results are separate from your transaction forecasts.")
        if st.button("Research & Evaluation", key="open_research_page", use_container_width=True):
            st.session_state.active_research_page = True
    page = "Research" if st.session_state.get("active_research_page") else selected_page
    st.markdown("---")
    st.markdown(f"**{st.session_state.user_name or 'Account'}**")
    _sidebar_role_placeholder = st.empty()
    if st.button("Logout", key="_logout_button", use_container_width=True):
        warning = None
        try:
            response = requests.post(f"{BASE_URL}/logout", headers=auth_headers(), timeout=REQUEST_TIMEOUT)
            if response.status_code != 200:
                warning = "You were logged out on this device, but server-side session revocation could not be confirmed."
        except Exception:
            warning = "You were logged out on this device, but the server could not be reached to revoke the token."
        reset_session()
        clear_dashboard_widget_state()
        st.session_state.logout_warning = warning
        st.rerun()

header_left, header_period, header_import = st.columns([1.6, 2.3, 1.5])
header_left.markdown(
    f"<div class='topbar-crumb'><strong>Expense Intelligence</strong> &nbsp;/&nbsp; {html_escape(str(page))}</div>",
    unsafe_allow_html=True,
)
period_label = header_period.radio(
    "Date period",
    ["All time", "30d", "90d", "YTD"],
    horizontal=True,
    label_visibility="collapsed",
    key="date_filter",
)
period = {"All time": "all"}.get(period_label, period_label.lower())
header_import.button(
    "＋ Import",
    key="header_import_statement",
    type="primary",
    use_container_width=True,
    on_click=navigate_workspace,
    args=("Import Statements",),
)

needs_overview = page in {"Overview", "Transactions", "Forecast & Alerts", "Settings", "Research"}
overview = {}
if needs_overview:
    with st.spinner("Loading your financial overview..."):
        overview = safe_get("dashboard-overview", {}, params={"range": period})

summary = overview.get("summary", {})
categories = overview.get("categories", [])
trend = overview.get("trend", [])
insights = overview.get("insights", {})
recent_transactions = overview.get("transactions", [])
coverage = overview.get("coverage", {})
forecast = overview.get("forecast", {})
anomalies = overview.get("anomalies", {})
research_evaluation = overview.get("research_evaluation", {})
transaction_count = int(overview.get("transactions_total", 0) or 0)
needs_categorization_count = int(overview.get("needs_categorization_count", 0) or 0)
category_options = overview.get("available_categories", [])
account_currency = overview.get("account_currency") if overview.get("account_currency") == "INR" else None
currency_unit = "INR" if account_currency == "INR" else "units"
amount_axis_label = "Amount (INR)" if account_currency == "INR" else "Imported amount units"
amount_column_label = "Amount (INR)" if account_currency == "INR" else "Amount (imported units)"
currency_status_label = "INR (confirmed)" if account_currency == "INR" else "currency not identified"
_sidebar_currency_label = "INR" if account_currency == "INR" else "imported amount units"
_sidebar_role_placeholder.caption(f"{st.session_state.current_role.title()} account · {_sidebar_currency_label}")
api_available = bool(overview)

if st.session_state.action_notice:
    st.success(st.session_state.action_notice)
    st.session_state.action_notice = None

st.markdown(f"<div class='brand-mark'>{page}</div>", unsafe_allow_html=True)
st.title(page)


def format_amount(value):
    return f"{safe_number(value):,.2f} {currency_unit}"


def show_cashflow_chart(rows):
    if not rows:
        st.info("Monthly cash-flow history is not available for this period yet.")
        return
    frame = pd.DataFrame(rows)
    for column in ("income", "expenses"):
        frame[column] = pd.to_numeric(frame.get(column, 0), errors="coerce").fillna(0)
    fig = px.bar(
        frame, x="month", y=["income", "expenses"], barmode="group",
        title="Monthly income and expenses",
        labels={"value": amount_axis_label, "month": "Month", "variable": "Series"},
        color_discrete_map={"income": "#0F766E", "expenses": "#D97706"},
    )
    fig.update_traces(hovertemplate=f"%{{x}}<br>%{{y:,.2f}} {currency_unit}<extra>%{{fullData.name}}</extra>")
    fig.update_layout(
        template="plotly_white",
        paper_bgcolor="rgba(0,0,0,0)",
        plot_bgcolor="rgba(0,0,0,0)",
        font={"color": "#172B4D"},
        margin={"l": 28, "r": 18, "t": 48, "b": 26},
        legend={"title": {"text": "Series"}, "font": {"color": "#334155"}},
    )
    st.plotly_chart(fig, use_container_width=True, config={"displayModeBar": False})


def show_category_chart(rows):
    if not rows:
        st.info("No categorized expenses are available for this period.")
        return
    frame = pd.DataFrame(rows)
    frame["total"] = pd.to_numeric(frame["total"], errors="coerce").fillna(0).abs()
    left, right = st.columns([1.05, 1])
    with left:
        fig = px.bar(
            frame.sort_values("total"), x="total", y="category", orientation="h",
            title="Spending by category", labels={"total": amount_axis_label, "category": ""},
            color_discrete_sequence=["#0F766E"],
        )
        fig.update_layout(
            template="plotly_white",
            paper_bgcolor="rgba(0,0,0,0)",
            plot_bgcolor="rgba(0,0,0,0)",
            font={"color": "#172B4D"},
            margin={"l": 28, "r": 18, "t": 48, "b": 26},
        )
        st.plotly_chart(fig, use_container_width=True, config={"displayModeBar": False})
    with right:
        palette = px.colors.qualitative.Safe
        fig = px.pie(
            frame,
            values="total",
            names="category",
            hole=0.58,
            title="Expense distribution",
            color_discrete_sequence=palette,
        )
        fig.update_traces(
            textposition="inside",
            textinfo="percent",
            insidetextorientation="horizontal",
            hovertemplate=f"%{{label}}<br>%{{value:,.2f}} {currency_unit} (%{{percent}})<extra></extra>",
        )
        fig.update_layout(
            template="plotly_white",
            paper_bgcolor="rgba(0,0,0,0)",
            font={"color": "#172B4D"},
            height=330,
            showlegend=False,
            uniformtext={"minsize": 10, "mode": "hide"},
            margin={"l": 12, "r": 12, "t": 48, "b": 12},
        )
        st.plotly_chart(fig, use_container_width=True, config={"displayModeBar": False})
        # Render the category legend as wrapping HTML chips below the chart so
        # Plotly's SVG legend can never overlap the donut ring at any viewport width.
        total_sum = float(frame["total"].sum()) or 1.0
        legend_items = []
        for idx, row in enumerate(frame.itertuples(index=False)):
            color = palette[idx % len(palette)]
            pct = (float(row.total) / total_sum) * 100.0
            label = html_escape(str(row.category))
            legend_items.append(
                f"<span style='display:inline-flex;align-items:center;gap:5px;white-space:nowrap;'>"
                f"<span style='width:9px;height:9px;border-radius:2px;background:{color};display:inline-block;'></span>"
                f"<span>{label} ({pct:.1f}%)</span></span>"
            )
        st.markdown(
            "<div style='display:flex;flex-wrap:wrap;gap:6px 12px;padding:8px 12px;"
            "background:#FFFFFF;border:1px solid #D0DDE0;border-radius:10px;"
            "font-size:11.5px;color:#334155;line-height:1.4;'>"
            + "".join(legend_items)
            + "</div>",
            unsafe_allow_html=True,
        )


def show_coverage_summary(coverage_data, *, compact=False):
    cov = coverage_data or {}
    if not cov.get("has_coverage"):
        st.info(
            "Statement coverage has not been confirmed yet. Metrics reflect imported "
            "transactions only; missing months are unknown, not zero spending."
        )
        return
    complete = list(cov.get("complete_months") or [])
    partial = list(cov.get("partial_months") or [])
    uncovered = list(cov.get("uncovered_months") or [])
    consecutive = list(cov.get("trailing_consecutive_complete_months") or [])
    if not compact:
        row1 = st.columns(2)
        row1[0].metric("Complete months", f"{len(complete):,}")
        row1[1].metric("Consecutive complete", f"{len(consecutive):,}")
        row2 = st.columns(2)
        row2[0].metric("Partial months", f"{len(partial):,}")
        row2[1].metric("Uncovered months", f"{len(uncovered):,}")
    summary_parts = [
        f"Statement coverage: {len(complete):,} complete",
        f"{len(partial):,} partial",
        f"{len(uncovered):,} uncovered month(s)",
    ]
    detail_parts = []
    if partial:
        shown = ", ".join(partial[:6]) + ("…" if len(partial) > 6 else "")
        detail_parts.append(f"Partial: {shown}")
    if uncovered:
        shown = ", ".join(uncovered[:6]) + ("…" if len(uncovered) > 6 else "")
        detail_parts.append(f"Uncovered: {shown}")
    if detail_parts:
        st.warning(
            " · ".join(summary_parts)
            + ". "
            + " | ".join(detail_parts)
            + ". Missing coverage is unknown, never zero spending."
        )
    else:
        st.caption(" · ".join(summary_parts) + ".")


def build_forecast_figure(forecast_data, *, unit_label="units", axis_label="Expense (imported amount units)"):
    """Build the Forecast Plotly figure keeping complete, partial, and missing months distinct."""
    actuals = forecast_data.get("historical_actuals", [])
    if not actuals:
        return None
    frame = pd.DataFrame(actuals)
    frame["total"] = pd.to_numeric(frame["total"], errors="coerce")
    if "coverage_status" not in frame:
        frame["coverage_status"] = "uncovered"
    else:
        frame["coverage_status"] = frame["coverage_status"].fillna("uncovered").astype(str)
    months_order = list(frame["month"])
    complete_y = [
        float(val) if status == "complete" and pd.notna(val) else None
        for val, status in zip(frame["total"], frame["coverage_status"])
    ]
    complete_frame = pd.DataFrame({
        "month": months_order,
        "total": complete_y,
        "coverage_status": list(frame["coverage_status"]),
    })
    title = (
        "Historical actuals and future estimate"
        if forecast_data.get("available")
        else "Historical actuals"
    )
    fig = px.line(
        complete_frame,
        x="month",
        y="total",
        markers=True,
        title=title,
        labels={"total": axis_label, "month": "Month"},
        color_discrete_sequence=["#0F766E"],
        hover_data={"coverage_status": True},
    )
    fig.update_traces(
        name="Complete months (actuals)",
        showlegend=True,
        connectgaps=False,
        hovertemplate=f"%{{x}}<br>%{{y:,.2f}} {unit_label}<br>coverage_status=%{{customdata[0]}}<extra>Complete months (actuals)</extra>",
    )
    partial_rows = frame[(frame["coverage_status"] == "partial") & frame["total"].notna()]
    if not partial_rows.empty:
        fig.add_scatter(
            x=list(partial_rows["month"]),
            y=list(partial_rows["total"]),
            mode="markers",
            name="Partial months (incomplete)",
            marker={
                "size": 10,
                "symbol": "circle-open",
                "color": "#D97706",
                "line": {"width": 2.5, "color": "#D97706"},
            },
            customdata=[[status] for status in partial_rows["coverage_status"]],
            hovertemplate=f"%{{x}}<br>%{{y:,.2f}} {unit_label}<br>coverage_status=%{{customdata[0]}} (incomplete)<extra>Partial months (incomplete)</extra>",
        )
    uncovered_rows = frame[(frame["coverage_status"] == "uncovered") & frame["total"].notna()]
    if not uncovered_rows.empty:
        fig.add_scatter(
            x=list(uncovered_rows["month"]),
            y=list(uncovered_rows["total"]),
            mode="markers",
            name="Uncovered months (imported only)",
            marker={"size": 9, "symbol": "x", "color": "#64748B"},
            customdata=[[status] for status in uncovered_rows["coverage_status"]],
            hovertemplate=f"%{{x}}<br>%{{y:,.2f}} {unit_label}<br>coverage_status=%{{customdata[0]}} (imported only)<extra>Uncovered months</extra>",
        )
    if forecast_data.get("available"):
        fig.add_scatter(
            x=[forecast_data.get("forecast_month")],
            y=[forecast_data.get("forecast_amount")],
            mode="markers",
            name="Future forecast",
            marker={"size": 13, "symbol": "diamond", "color": "#0F766E"},
        )
        if forecast_data.get("forecast_month") not in months_order:
            months_order.append(forecast_data.get("forecast_month"))
    fig.update_xaxes(categoryorder="array", categoryarray=months_order)
    fig.update_layout(
        template="plotly_white",
        paper_bgcolor="rgba(0,0,0,0)",
        plot_bgcolor="rgba(0,0,0,0)",
        font={"color": "#172B4D"},
        margin={"l": 28, "r": 18, "t": 48, "b": 48},
        legend={"orientation": "h", "yanchor": "top", "y": -0.18, "xanchor": "center", "x": 0.5},
    )
    return fig


def show_forecast():
    st.subheader("Monthly expense forecast")
    if period != "all":
        st.caption("Forecast and statement coverage always use your full imported account history, regardless of the selected date period.")
    if not forecast:
        st.info("Forecast details are unavailable because the backend did not return a result.")
        return
    forecast_coverage = forecast.get("coverage") or coverage
    show_coverage_summary(forecast_coverage, compact=False)
    forecast_currency_text = (
        "Confirmed account currency: INR. No conversion is performed."
        if account_currency == "INR"
        else forecast.get("currency", "Amounts are shown in imported units; currency is unknown.")
    )
    st.caption(
        f"Horizon: {forecast.get('horizon_months', '—')} month(s) · "
        f"Consecutive complete months used: {forecast.get('history_months', 0)} · "
        f"Expense transactions used: {forecast.get('history_transactions', 0)}. "
        f"{forecast_currency_text}"
    )
    fig = build_forecast_figure(
        forecast,
        unit_label=currency_unit,
        axis_label="Expense (INR)" if account_currency == "INR" else "Expense (imported amount units)",
    )
    if fig is not None:
        st.plotly_chart(fig, use_container_width=True, config={"displayModeBar": False})
    if forecast.get("available"):
        forecast_metric_unit = "INR" if account_currency == "INR" else "imported units"
        st.metric(f"Forecast · {forecast.get('forecast_month')} ({forecast_metric_unit})", format_amount(forecast.get("forecast_amount")))
        st.write(forecast.get("method", ""))
        st.caption(forecast.get("limitations", ""))
    else:
        st.info(forecast.get("reason") or "There is not enough confirmed statement coverage to produce a reliable forecast.")
    evaluation = forecast.get("evaluation", {})
    st.markdown("#### Chronological holdout evaluation")
    if evaluation.get("available") and all(evaluation.get(key) is not None for key in ("mae", "rmse", "baseline_mae", "baseline_rmse")):
        error_unit_text = "INR" if account_currency == "INR" else "imported amount units"
        st.caption(f"{evaluation.get('periods')} chronological evaluation periods · errors are in {error_unit_text}.")
        st.dataframe(pd.DataFrame([
            {"Method": "Recent-month mean", "MAE": evaluation["mae"], "RMSE": evaluation["rmse"]},
            {"Method": "Last-month baseline", "MAE": evaluation["baseline_mae"], "RMSE": evaluation["baseline_rmse"]},
        ]), use_container_width=True, hide_index=True)
    else:
        st.info(evaluation.get("reason") or "Evaluation metrics are not available because there is insufficient holdout history.")


if page == "Overview":
    if not api_available:
        st.error("The financial overview could not be loaded. Check that the configured API is available and try again.")
    elif transaction_count == 0:
        st.info("No transactions yet. Import a CSV or PDF statement to build your overview.")
        show_coverage_summary(coverage, compact=True)
    else:
        safe_name = html_escape(str(st.session_state.user_name or "there"))
        currency_intro = (
            "confirmed INR account currency; no conversion is performed"
            if account_currency == "INR"
            else "shown in imported amount units; currency is unknown unless confirmed and no conversion is performed"
        )
        st.markdown(
            f"<div class='overview-welcome'><div><h2>Welcome back, {safe_name}</h2>"
            f"<p>Your account has {transaction_count:,} imported transactions. "
            f"KPIs and charts below reflect {html_escape(period_label)} ({currency_intro}).</p>"
            f"</div></div>",
            unsafe_allow_html=True,
        )
        if needs_categorization_count > 0:
            warn_col, nav_col = st.columns([2.2, 1.3])
            warn_col.warning(
                f"{needs_categorization_count:,} transaction(s) need categorization review. "
                f"Period: {period_label}."
            )
            if nav_col.button(
                "Review transactions",
                key="overview_review_transactions",
                type="primary",
                use_container_width=True,
            ):
                st.session_state["_pending_workspace_page"] = "Transactions"
                st.rerun()
        income = safe_number(summary.get("total_income", 0))
        expenses = abs(safe_number(summary.get("total_expense", 0)))
        net_flow = safe_number(summary.get("total", 0))
        savings_percent = safe_number(summary.get("savings_percent", 0))
        kpi_row1 = st.columns(2)
        kpi_row1[0].metric("Total income", format_amount(income))
        kpi_row1[1].metric("Total expenses", format_amount(expenses))
        kpi_row2 = st.columns(2)
        kpi_row2[0].metric("Net transaction flow", format_amount(net_flow), help="Net sum of imported transactions; this is not a bank balance.")
        kpi_row2[1].metric("Savings percentage", f"{savings_percent:.1f}%")
        st.caption(f"{transaction_count:,} total imported transactions · {currency_status_label}")
        show_coverage_summary(coverage, compact=True)
        if period != "all":
            st.caption("Statement coverage reflects all confirmed periods across your full account history, not only the selected date period.")
        show_cashflow_chart(trend)
        show_category_chart(categories)
        st.subheader("Recent transactions")
        if period != "all":
            st.caption("Showing the latest imported transactions across your full account history.")
        if recent_transactions:
            recent = pd.DataFrame(recent_transactions, columns=["date", "description", "amount", "category"])
            recent["amount"] = pd.to_numeric(recent["amount"], errors="coerce")
            recent = recent.rename(columns={"date": "Date", "description": "Description", "amount": amount_column_label, "category": "Category"})
            st.dataframe(recent, use_container_width=True, hide_index=True)
        else:
            st.info("No recent transaction rows are available.")

elif page == "Transactions":
    st.caption(f"{transaction_count:,} total imported transactions in your account. Showing results for {period_label} (plus any filters below) in pages.")
    filter_col1, filter_col2 = st.columns([2, 1])
    search = filter_col1.text_input("Search description", key="transaction_search")
    selected_category = filter_col2.selectbox("Category", ["All categories"] + list(category_options), key="transaction_category")
    date_cols = st.columns(2)
    date_from = date_cols[0].date_input("From date", value=None, key="transaction_date_from")
    date_to = date_cols[1].date_input("To date", value=None, key="transaction_date_to")
    filter_signature = (period, search, selected_category, date_from, date_to)
    if st.session_state.get("filtered_export_filter_signature") != filter_signature:
        st.session_state.filtered_export_csv = None
        st.session_state.filtered_export_filter_signature = filter_signature
    page_size = 100
    page_number = st.number_input("Page", min_value=1, value=1, step=1, key="transaction_page")
    query = {"limit": page_size, "offset": (int(page_number) - 1) * page_size}
    if period == "30d":
        query["date_from"] = (date.today() - timedelta(days=30)).isoformat()
    elif period == "90d":
        query["date_from"] = (date.today() - timedelta(days=90)).isoformat()
    elif period == "ytd":
        query["date_from"] = date(date.today().year, 1, 1).isoformat()
    if search.strip(): query["search"] = search.strip()
    if selected_category != "All categories": query["category"] = selected_category
    if date_from:
        requested_start = date_from.isoformat()
        query["date_from"] = max(query.get("date_from", requested_start), requested_start)
    if date_to: query["date_to"] = date_to.isoformat()
    if date_from and date_to and date_from > date_to:
        st.error("The start date must be on or before the end date.")
    else:
        try:
            response = requests.get(f"{BASE_URL}/transactions", params=query, headers=auth_headers(), timeout=REQUEST_TIMEOUT)
            if response.status_code == 200:
                rows = response.json()
                if rows:
                    review_rows = [
                        row for row in rows
                        if row.get("id") is not None and bool(row.get("needs_categorization"))
                    ]
                    if review_rows:
                        with st.expander(
                            f"Needs categorization ({len(review_rows):,} on this page)",
                            expanded=True,
                        ):
                            st.caption(
                                "Review unassigned or Others transactions. Categories are validated and saved by the server for your account only."
                            )
                            if not category_options:
                                st.info("Supported categories are unavailable; reload when the API is ready.")
                            max_review_cards = 25
                            for review_row in review_rows[:max_review_cards]:
                                tx_id = review_row["id"]
                                safe_desc = html_escape(
                                    str(review_row.get("description") or "Unknown description")
                                )
                                with st.container(border=True):
                                    st.markdown(f"**{safe_desc}**")
                                    st.caption(
                                        f"{review_row.get('date', '')} · {format_amount(review_row.get('amount', 0))}"
                                    )
                                    cat_col, save_col = st.columns([2.5, 1.2])
                                    category_choices = ["Choose a category..."] + list(category_options)
                                    selected_cat = cat_col.selectbox(
                                        "Category",
                                        category_choices,
                                        key=f"manual_category_{tx_id}",
                                        label_visibility="collapsed",
                                    )
                                    save_clicked = save_col.button(
                                        "Save Category",
                                        key=f"save_category_{tx_id}",
                                        type="primary",
                                        use_container_width=True,
                                        disabled=(selected_cat == category_choices[0] or not category_options),
                                    )
                                    remember_col, match_col = st.columns(2)
                                    remember_rule = remember_col.checkbox(
                                        "Remember this merchant for future transactions",
                                        key=f"remember_merchant_{tx_id}",
                                    )
                                    apply_matching = match_col.checkbox(
                                        "Apply to matching uncategorized transactions",
                                        value=False,
                                        key=f"apply_matching_{tx_id}",
                                    )
                                    if save_clicked:
                                        try:
                                            saved = requests.put(
                                                f"{BASE_URL}/transactions/{tx_id}/category",
                                                json={
                                                    "category": selected_cat,
                                                    "remember_merchant": bool(remember_rule),
                                                    "apply_to_matching": bool(apply_matching),
                                                },
                                                headers=auth_headers(),
                                                timeout=REQUEST_TIMEOUT,
                                            )
                                            if saved.status_code == 200:
                                                result = saved.json()
                                                updated_count = int(result.get("transactions_updated", 1) or 1)
                                                message = f"Category updated for {updated_count:,} transaction(s)."
                                                if result.get("merchant_rule_saved"):
                                                    message += " Merchant rule saved for future imports."
                                                clear_categorization_widget_keys()
                                                st.session_state.filtered_export_csv = None
                                                st.session_state.action_notice = message
                                                st.rerun()
                                            elif saved.status_code == 401:
                                                handle_unauthorized(saved)
                                            else:
                                                st.error(response_detail(saved, "Category could not be saved."))
                                        except Exception:
                                            st.error("Could not reach the category service. The saved category was not changed.")
                            if len(review_rows) > max_review_cards:
                                st.caption(
                                    f"Showing the first {max_review_cards:,} of {len(review_rows):,} transactions needing review on this page. Use search or filters to narrow results."
                                )
                    export_frame = pd.DataFrame(rows, columns=["date", "description", "amount", "category"])
                    display_frame = export_frame.rename(columns={"date": "Date", "description": "Description", "amount": amount_column_label, "category": "Category"})
                    st.dataframe(display_frame, use_container_width=True, hide_index=True)
                    with st.expander("Why was a transaction categorized this way?"):
                        sig_digest = hashlib.sha256(
                            json.dumps(
                                (st.session_state.user_id, period, search, selected_category, str(date_from), str(date_to), int(page_number)),
                                default=str,
                            ).encode("utf-8")
                        ).hexdigest()[:12]
                        selection_key = f"transaction_explanation_row_{sig_digest}"
                        row_options = list(range(len(rows)))
                        if st.session_state.get(selection_key) not in row_options:
                            st.session_state[selection_key] = row_options[0]
                        selected_index = st.selectbox(
                            "Transaction",
                            options=row_options,
                            format_func=lambda index: (
                                f"{rows[index].get('date', '')} · "
                                f"{rows[index].get('description', '')} · "
                                f"{rows[index].get('category', '')}"
                            ),
                            key=selection_key,
                        )
                        selected_row = rows[selected_index]
                        explanation = selected_row.get("categorization_explanation") or {}
                        rationale = format_categorization_explanation(explanation)
                        st.caption(rationale["method_label"])
                        st.write(rationale["message"])
                        if explanation.get("basis"):
                            st.caption(explanation["basis"])
                    st.download_button("Export current page as CSV", safe_csv_bytes(export_frame), "transactions_page.csv", "text/csv")
                    if response.headers.get("X-Has-More") == "true":
                        st.caption("More results are available on the next page.")
                else:
                    st.info("No transactions match these filters.")
            elif response.status_code == 401:
                handle_unauthorized(response)
            else:
                st.error(response_detail(response, "Transactions could not be loaded."))
        except Exception:
            st.error("Could not reach the transaction service. Please try again.")
    if st.button("Prepare CSV export of all filtered results", key="prepare_all_export"):
        export_query = {key: value for key, value in query.items() if key not in {"limit", "offset"}}
        try:
            response = requests.get(f"{BASE_URL}/transactions", params=export_query, headers=auth_headers(), timeout=REQUEST_TIMEOUT)
            if response.status_code == 200:
                export_rows = response.json()
                export_frame = pd.DataFrame(export_rows, columns=["date", "description", "amount", "category"])
                st.session_state.filtered_export_csv = safe_csv_bytes(export_frame)
                st.success(f"Prepared {len(export_frame):,} filtered rows for export.")
            elif response.status_code == 401:
                handle_unauthorized(response)
            else:
                st.error(response_detail(response, "CSV export could not be prepared."))
        except Exception:
            st.error("Could not reach the transaction service. Please try again.")
    if st.session_state.get("filtered_export_csv") is not None:
        st.download_button("Download all filtered transactions", st.session_state.filtered_export_csv, "transactions_filtered.csv", "text/csv", key="download_all_transactions")

elif page == "Forecast & Alerts":
    selected_view = st.radio(
        "Forecast and alerts view",
        ["Forecast", "Analytics", "Unusual spending"],
        horizontal=True,
        label_visibility="collapsed",
        key="forecast_alert_view",
    )
    if not api_available:
        st.error("Forecast and analytics could not be loaded because the API did not return an overview.")
    elif selected_view == "Forecast":
        show_forecast()
    elif selected_view == "Analytics":
        if transaction_count == 0:
            st.info("Import statement data to see spending summaries and trends.")
        else:
            st.subheader("Cash-flow patterns")
            st.caption(f"Charts and summaries below reflect {period_label} (monthly averages use complete covered months only).")
            show_cashflow_chart(trend)
            show_category_chart(categories)
            st.subheader("Spending summaries")
            for insight in insights.get("insights", []):
                st.write(f"• {insight}")
            if not insights.get("insights"):
                st.info("There are no summaries for this period yet.")
    else:
        if transaction_count == 0:
            st.info("Import transactions to review possible unusual-spending patterns.")
        else:
            st.subheader("Possible unusual spending")
            st.caption(anomalies.get("label", "Flags are indicators for review, not confirmed fraud."))
            st.caption("Uses your full imported expense history across all dates, regardless of the selected date period.")
            insufficient_cats = list(anomalies.get("insufficient_history_categories") or [])
            assessed_cats = list(anomalies.get("assessed_categories") or [])
            if insufficient_cats:
                st.warning(
                    "Insufficient historical category data to reliably assess: "
                    + ", ".join(insufficient_cats)
                    + ". "
                    + str(
                        anomalies.get(
                            "sparse_history_message",
                            "At least 3 earlier same-category transactions are required before a flag can be considered.",
                        )
                    )
                )
            flags = anomalies.get("flags", [])
            if flags:
                st.dataframe(pd.DataFrame([{"Date": f.get("date"), "Description": f.get("description"), "Category": f.get("category"), amount_column_label: f.get("amount"), "Reason": f.get("reason")} for f in flags]), use_container_width=True, hide_index=True)
            elif not assessed_cats:
                st.info("No category currently has enough earlier expense transactions for a reliable assessment.")
            else:
                st.info("No transactions were flagged among categories with sufficient history.")

elif page == "Import Statements":
    st.subheader("Bring your statement in")
    if st.session_state.get("upload_notice"):
        st.success(st.session_state.upload_notice)
        st.session_state.upload_notice = None
    max_mb = max(1, int(os.getenv("MAX_UPLOAD_SIZE_MB", "10")))
    max_rows = max(1, int(os.getenv("MAX_UPLOAD_ROWS", "5000")))
    st.caption(f"CSV, XLS, XLSX, TSV, HTML/HTM, and text-based PDF (scanned PDFs/OCR are unsupported) · up to {max_mb} MB and {max_rows:,} rows/transactions.")
    mode_label = st.radio(
        "Import mode",
        ["Append to existing history", "Replace all history"],
        horizontal=True,
        key="statement_import_mode",
    )
    import_mode = "append" if mode_label.startswith("Append") else "replace"
    if import_mode == "append":
        st.info("Append preserves existing transactions. Possible duplicates are suggestions only; repeated purchases are kept unless you explicitly exclude a row.")
    else:
        st.warning("Replace removes only your existing transactions after every row has been reviewed and the import is confirmed.")
    uploaded_file = st.file_uploader(
        "Choose a statement file",
        type=["csv", "xls", "xlsx", "tsv", "html", "htm", "pdf"],
        max_upload_size=max_mb,
        key="statement_upload",
    )
    if uploaded_file:
        file_bytes = uploaded_file.getvalue()
        ext = uploaded_file.name.rsplit(".", 1)[-1].lower()
        file_digest = hashlib.sha256(file_bytes).hexdigest()
        upload_key = (st.session_state.user_id, uploaded_file.name, file_digest, import_mode)
        st.caption(f"Selected {uploaded_file.name} · {len(file_bytes) / (1024 * 1024):.2f} MB")
        processed_key = st.session_state.get("processed_upload_key")
        if isinstance(processed_key, tuple) and len(processed_key) == 4 and processed_key[:3] == upload_key[:3]:
            st.info(
                f"This exact file was already imported in this session ({str(processed_key[3]).title()} mode). "
                "Preview again only if you intend to perform another import."
            )
        elif processed_key is not None:
            st.session_state.processed_upload_key = None
        if st.session_state.get("statement_preview_key") not in (None, upload_key):
            clear_statement_state(include_notices=False, include_mode=False)

        content_types = {
            "csv": "text/csv",
            "xls": "application/vnd.ms-excel",
            "xlsx": "application/vnd.openxmlformats-officedocument.spreadsheetml.sheet",
            "tsv": "text/tab-separated-values",
            "html": "text/html",
            "htm": "text/html",
            "pdf": "application/pdf",
        }
        files = {"file": (uploaded_file.name, file_bytes, content_types.get(ext, "application/octet-stream"))}

        def review_signature(payload):
            return json.dumps(payload, sort_keys=True, separators=(",", ":"), default=str)

        def post_statement(payload):
            data = {"mode": import_mode, **payload}
            return requests.post(
                f"{BASE_URL}/upload",
                headers=auth_headers(),
                files=files,
                data=data,
                timeout=REQUEST_TIMEOUT,
            )

        if st.button("Preview and validate statement", key=f"preview_statement_{file_digest[:12]}", type="primary"):
            try:
                with st.spinner("Reading the statement and checking its rows..."):
                    response = post_statement({"preview_only": "true"})
                if response.status_code == 200:
                    result = response.json()
                    clear_statement_widget_keys()
                    st.session_state.processed_upload_key = None
                    st.session_state.statement_preview_key = upload_key
                    st.session_state.statement_preview = result
                    empty_review = {"corrections": {}, "exclude_invalid_rows": [], "exclude_duplicate_rows": []}
                    st.session_state.statement_review_payload = empty_review
                    if not result.get("invalid_rows") and not result.get("duplicate_candidates"):
                        st.session_state.statement_reviewed_signature = review_signature(empty_review)
                    else:
                        st.session_state.statement_reviewed_signature = None
                    st.rerun()
                elif response.status_code == 401:
                    handle_unauthorized(response)
                else:
                    st.error(response_detail(response, "The statement could not be previewed. No transaction data was changed."))
            except Exception:
                st.error("The preview service could not be reached. No transaction data was changed.")

        preview_key = st.session_state.get("statement_preview_key")
        preview = (
            st.session_state.get("statement_preview")
            if preview_key == upload_key and isinstance(preview_key, tuple) and preview_key[0] == st.session_state.user_id
            else None
        )
        if preview:
            st.markdown("#### Server-validated preview")
            count_row1 = st.columns(3)
            for column, label, value in zip(
                count_row1,
                ("Rows detected", "Valid", "Invalid"),
                ("rows_detected", "rows_valid", "rows_invalid"),
            ):
                column.metric(label, int(preview.get(value) or 0))
            count_row2 = st.columns(3)
            for column, label, value in zip(
                count_row2,
                ("Corrected", "Excluded", "Accepted"),
                ("rows_corrected", "rows_excluded", "rows_accepted"),
            ):
                column.metric(label, int(preview.get(value) or 0))
            totals = st.columns(2)
            preview_currency = preview.get("account_currency")
            unit_label = "INR" if preview_currency == "INR" else "units"
            totals[0].metric("Income (accepted rows)", f"{float(preview.get('total_income') or 0):,.2f} {unit_label}")
            totals[1].metric("Expenses (accepted rows)", f"{float(preview.get('total_expenses') or 0):,.2f} {unit_label}")
            if preview_currency == "INR":
                st.caption("Totals use currently accepted rows only (excluding invalid rows and excluded duplicates) in your confirmed INR account currency. No currency conversion is performed.")
            else:
                st.caption("Totals use currently accepted rows only (excluding invalid rows and excluded duplicates). Account currency is not yet confirmed as INR; no currency conversion is performed.")
            if preview.get("rows_skipped"):
                st.caption(f"{preview['rows_skipped']:,} row(s) are currently invalid, excluded, blank, or repeated header rows; invalid rows are listed below.")

            review_payload = dict(st.session_state.get("statement_review_payload") or {})
            review_payload["corrections"] = dict(review_payload.get("corrections") or {})
            review_payload["exclude_invalid_rows"] = list(review_payload.get("exclude_invalid_rows") or [])
            review_payload["exclude_duplicate_rows"] = list(review_payload.get("exclude_duplicate_rows") or [])
            unresolved_rows = preview.get("invalid_rows") or []
            duplicate_candidates = preview.get("duplicate_candidates") or []
            preview_revision = hashlib.sha256(
                json.dumps(
                    {"invalid_rows": unresolved_rows, "duplicate_candidates": duplicate_candidates},
                    sort_keys=True,
                    default=str,
                ).encode("utf-8")
            ).hexdigest()[:8]
            if unresolved_rows:
                st.markdown("#### Invalid-row review")
                st.caption("Correct the date, description, or amount, or check Exclude. The server revalidates every edited row before import.")
                invalid_frame = pd.DataFrame([
                    {
                        "row_number": row.get("row_number"),
                        "date": row.get("date", ""),
                        "description": row.get("description", ""),
                        "amount": row.get("amount", ""),
                        "reason": row.get("reason", "Invalid transaction row."),
                        "exclude": row.get("row_number") in review_payload["exclude_invalid_rows"],
                    }
                    for row in unresolved_rows
                ])
                edited_invalid = st.data_editor(
                    invalid_frame,
                    use_container_width=True,
                    hide_index=True,
                    key=f"invalid_rows_{file_digest[:12]}_{import_mode}_{preview_revision}",
                    disabled=["row_number", "reason"],
                    column_config={"exclude": st.column_config.CheckboxColumn("Exclude row", help="Exclude this row only after review.")},
                )
                for _, row in edited_invalid.iterrows():
                    row_number = int(row["row_number"])
                    source_row = next(item for item in unresolved_rows if int(item["row_number"]) == row_number)
                    if bool(row.get("exclude", False)):
                        if row_number not in review_payload["exclude_invalid_rows"]:
                            review_payload["exclude_invalid_rows"].append(row_number)
                        review_payload["corrections"].pop(str(row_number), None)
                        continue
                    if row_number in review_payload["exclude_invalid_rows"]:
                        review_payload["exclude_invalid_rows"].remove(row_number)
                    original_values = source_row.get("original") or {}
                    changes = dict(review_payload["corrections"].get(str(row_number), {}))
                    for field in ("date", "description", "amount"):
                        raw_value = row.get(field)
                        value = "" if raw_value is None or pd.isna(raw_value) else str(raw_value).strip()
                        baseline = str(original_values.get(field, source_row.get(field, "")) or "").strip()
                        if value != baseline:
                            changes[field] = value
                        else:
                            changes.pop(field, None)
                    if changes:
                        review_payload["corrections"][str(row_number)] = changes
                    else:
                        review_payload["corrections"].pop(str(row_number), None)

            if duplicate_candidates:
                st.markdown("#### Possible duplicate candidates")
                st.caption("These are suggestions only. Identical-looking transactions can be legitimate recurring purchases and remain included by default.")
                duplicate_frame = pd.DataFrame([
                    {
                        "row_number": item.get("row_number"),
                        "date": item.get("date"),
                        "description": item.get("description"),
                        "amount": item.get("amount"),
                        "reason": item.get("reason"),
                        "exclude": item.get("row_number") in review_payload["exclude_duplicate_rows"],
                    }
                    for item in duplicate_candidates
                ])
                edited_duplicates = st.data_editor(
                    duplicate_frame,
                    use_container_width=True,
                    hide_index=True,
                    key=f"duplicate_rows_{file_digest[:12]}_{import_mode}_{preview_revision}",
                    disabled=["row_number", "date", "description", "amount", "reason"],
                    column_config={"exclude": st.column_config.CheckboxColumn("Exclude from import", help="Leave unchecked to keep this transaction.")},
                )
                review_payload["exclude_duplicate_rows"] = [
                    int(row["row_number"]) for _, row in edited_duplicates.iterrows() if bool(row.get("exclude", False))
                ]

            review_payload["exclude_invalid_rows"] = sorted(set(review_payload["exclude_invalid_rows"]))
            review_payload["exclude_duplicate_rows"] = sorted(set(review_payload["exclude_duplicate_rows"]))
            signature = review_signature(review_payload)
            reviewed_signature = st.session_state.get("statement_reviewed_signature")
            st.markdown("#### Statement coverage period")
            extracted_start = preview.get("statement_period_start")
            extracted_end = preview.get("statement_period_end")
            extracted_source = preview.get("statement_period_source")
            default_cov_start = None
            default_cov_end = None
            if extracted_source == "extracted_metadata" and extracted_start and extracted_end:
                try:
                    default_cov_start = date.fromisoformat(str(extracted_start)[:10])
                    default_cov_end = date.fromisoformat(str(extracted_end)[:10])
                except ValueError:
                    default_cov_start = None
                    default_cov_end = None
            if default_cov_start and default_cov_end:
                st.success(
                    f"Detected statement period from metadata: {default_cov_start.isoformat()} "
                    f"to {default_cov_end.isoformat()}. Review or adjust before importing."
                )
            else:
                st.info(
                    "No explicit statement period was detected in this file. Enter the exact "
                    "statement start and end dates below. Coverage is never inferred from transaction dates."
                )
            cov_col1, cov_col2 = st.columns(2)
            cov_start = cov_col1.date_input(
                "Statement period start",
                value=default_cov_start,
                key=f"coverage_start_{file_digest[:12]}_{import_mode}",
            )
            cov_end = cov_col2.date_input(
                "Statement period end",
                value=default_cov_end,
                key=f"coverage_end_{file_digest[:12]}_{import_mode}",
            )
            accepted_rows = preview.get("transactions") or []
            coverage_valid = False
            coverage_source_label = "user confirmed"
            if cov_start is not None and cov_end is not None:
                if cov_end < cov_start:
                    st.error("Statement period end date must be on or after the start date.")
                else:
                    outside_period = False
                    for item in accepted_rows:
                        try:
                            tx_day = date.fromisoformat(str(item.get("date") or "")[:10])
                        except ValueError:
                            outside_period = True
                            break
                        if tx_day < cov_start or tx_day > cov_end:
                            outside_period = True
                            break
                    if outside_period:
                        st.error("One or more accepted transactions fall outside the selected statement coverage period.")
                    else:
                        coverage_valid = True
                        if (
                            extracted_source == "extracted_metadata"
                            and default_cov_start == cov_start
                            and default_cov_end == cov_end
                        ):
                            coverage_source_label = "extracted metadata"
                        st.caption(
                            f"Proposed coverage to record on commit: {cov_start.isoformat()} to "
                            f"{cov_end.isoformat()} ({coverage_source_label})."
                        )
            else:
                st.caption("Provide both statement period start and end dates to enable import.")

            needs_review = bool(unresolved_rows or duplicate_candidates)
            if needs_review:
                if st.button("Revalidate rows and save review choices", key=f"revalidate_statement_{file_digest[:12]}_{import_mode}"):
                    data = {
                        "preview_only": "true",
                        "corrections_json": json.dumps(review_payload["corrections"]),
                        "exclude_invalid_rows_json": json.dumps(review_payload["exclude_invalid_rows"]),
                        "exclude_duplicate_rows_json": json.dumps(review_payload["exclude_duplicate_rows"]),
                    }
                    if cov_start is not None and cov_end is not None and cov_end >= cov_start:
                        data["coverage_start"] = cov_start.isoformat()
                        data["coverage_end"] = cov_end.isoformat()
                    try:
                        with st.spinner("Revalidating your corrections and review choices..."):
                            response = post_statement(data)
                        if response.status_code == 200:
                            st.session_state.statement_preview = response.json()
                            st.session_state.statement_review_payload = review_payload
                            st.session_state.statement_reviewed_signature = signature
                            st.rerun()
                        elif response.status_code == 401:
                            handle_unauthorized(response)
                        else:
                            st.error(response_detail(response, "The review choices could not be validated."))
                    except Exception:
                        st.error("The review service could not be reached. No transaction data was changed.")
                if reviewed_signature != signature:
                    st.info("Save and revalidate any corrections or exclusion choices before importing.")
            else:
                st.session_state.statement_review_payload = review_payload
                if reviewed_signature is None:
                    st.session_state.statement_reviewed_signature = signature

            ready = not unresolved_rows and reviewed_signature == signature
            if unresolved_rows:
                st.error(f"{len(unresolved_rows):,} row(s) still need a valid correction or explicit exclusion.")
            # Fail closed: require an explicit checkbox unless the server
            # explicitly reports False (persisted INR account currency) and
            # never fabricate confirm_inr=True when no checkbox was shown.
            currency_confirmation_required = (
                preview.get("currency_confirmation_required") is not False
                or preview.get("account_currency") not in {"INR"}
            )
            if currency_confirmation_required:
                confirm_inr = st.checkbox(
                    "I confirm this statement and existing account history (if any) are in INR. No conversion is performed.",
                    value=bool(st.session_state.get("statement_confirm_inr")),
                    key=f"confirm_inr_{file_digest[:12]}_{import_mode}",
                )
                st.session_state.statement_confirm_inr = bool(confirm_inr)
            else:
                st.caption("Confirmed account currency: INR (persisted on your account). Foreign-currency statements remain rejected.")
                st.session_state.statement_confirm_inr = False
                confirm_inr = False
            if import_mode == "replace":
                confirm_replace = st.checkbox(
                    "I understand this will replace all existing transactions for my account.",
                    key=f"confirm_replace_{file_digest[:12]}",
                )
            else:
                confirm_replace = False
            excluded_count = len(review_payload["exclude_invalid_rows"]) + len(review_payload["exclude_duplicate_rows"])
            if excluded_count:
                confirm_exclusions = st.checkbox(
                    f"I reviewed and confirm excluding {excluded_count:,} selected row(s).",
                    key=f"confirm_exclusions_{hashlib.sha256(signature.encode()).hexdigest()[:12]}",
                )
            else:
                confirm_exclusions = False

            import_disabled = (
                not ready
                or not coverage_valid
                or (currency_confirmation_required and not confirm_inr)
                or (import_mode == "replace" and not confirm_replace)
                or (excluded_count > 0 and not confirm_exclusions)
            )
            if st.button("Import reviewed statement", key=f"import_statement_{file_digest[:12]}_{import_mode}", type="primary", disabled=import_disabled):
                data = {
                    "preview_only": "false",
                    "confirm_replace": str(bool(confirm_replace)).lower(),
                    "confirm_inr": str(bool(confirm_inr)).lower(),
                    "confirm_exclusions": str(bool(confirm_exclusions)).lower(),
                    "corrections_json": json.dumps(review_payload["corrections"]),
                    "exclude_invalid_rows_json": json.dumps(review_payload["exclude_invalid_rows"]),
                    "exclude_duplicate_rows_json": json.dumps(review_payload["exclude_duplicate_rows"]),
                    "coverage_start": cov_start.isoformat(),
                    "coverage_end": cov_end.isoformat(),
                }
                try:
                    with st.spinner("Revalidating and importing the statement..."):
                        response = post_statement(data)
                    if response.status_code == 200:
                        result = response.json()
                        accepted = int(result.get("rows_loaded") or 0)
                        clear_statement_state(include_notices=True, include_mode=True)
                        st.session_state.processed_upload_key = upload_key
                        currency_suffix = " Account currency confirmed as INR." if result.get("currency_persisted") else ""
                        coverage_suffix = " Statement coverage recorded." if result.get("coverage_recorded") else ""
                        st.session_state.upload_notice = (
                            f"{accepted:,} transaction(s) imported using {import_mode.title()} mode."
                            f"{currency_suffix}{coverage_suffix}"
                        )
                        st.rerun()
                    elif response.status_code == 401:
                        handle_unauthorized(response)
                    else:
                        st.error(response_detail(response, "The statement was not imported. Existing history remains unchanged unless the server returned success."))
                except Exception:
                    st.error("The import service could not be reached. No successful response was received; existing history remains unchanged.")
            if accepted_rows:
                st.markdown("#### Transactions currently selected for import")
                visible_rows = accepted_rows[:50]
                st.dataframe(pd.DataFrame(visible_rows), use_container_width=True, hide_index=True)
                if len(accepted_rows) > len(visible_rows):
                    st.caption(f"Showing the first {len(visible_rows):,} of {len(accepted_rows):,} accepted rows.")
    else:
        if st.session_state.get("processed_upload_key") is not None:
            st.session_state.processed_upload_key = None
        if st.session_state.get("statement_preview_key") is not None:
            clear_statement_state(include_notices=False, include_mode=False)
    with st.expander("Record a zero-transaction statement period"):
        st.caption(
            "Confirm a bank statement period that had zero transactions without inventing "
            "placeholder rows or modifying existing transactions."
        )
        zc_col1, zc_col2 = st.columns(2)
        zero_start = zc_col1.date_input("Coverage start date", value=None, key="zero_cov_start")
        zero_end = zc_col2.date_input("Coverage end date", value=None, key="zero_cov_end")
        zero_confirm = st.checkbox(
            "I confirm this statement covers the selected period with zero transactions.",
            key="zero_cov_confirm",
        )
        zero_valid = (
            zero_start is not None
            and zero_end is not None
            and zero_end >= zero_start
            and bool(zero_confirm)
        )
        if zero_start is not None and zero_end is not None and zero_end < zero_start:
            st.error("Coverage end date must be on or after the start date.")
        if st.button("Record coverage", key="zero_cov_submit", disabled=not zero_valid):
            try:
                cov_response = requests.post(
                    f"{BASE_URL}/statement-coverage",
                    headers=auth_headers(),
                    json={
                        "period_start": zero_start.isoformat(),
                        "period_end": zero_end.isoformat(),
                        "confirm_zero_transactions": True,
                    },
                    timeout=REQUEST_TIMEOUT,
                )
                if cov_response.status_code == 200:
                    st.session_state.upload_notice = (
                        f"Zero-transaction statement coverage recorded for "
                        f"{zero_start.isoformat()} to {zero_end.isoformat()}."
                    )
                    st.session_state.pop("zero_cov_start", None)
                    st.session_state.pop("zero_cov_end", None)
                    st.session_state.pop("zero_cov_confirm", None)
                    st.rerun()
                elif cov_response.status_code == 401:
                    handle_unauthorized(cov_response)
                else:
                    st.error(response_detail(cov_response, "Statement coverage could not be recorded."))
            except Exception:
                st.error("Could not reach the statement coverage service.")
    st.download_button("Download CSV template", "Date,Description,Amount\n", "expense_template.csv", "text/csv")

elif page == "Settings":
    st.subheader("Account and data controls")
    st.info("Password changes are handled through the password-recovery email flow. Account identity and data remain private to your session.")
    st.caption("Bank-account connections are not supported yet; data comes from imported statements and is shown without currency conversion.")
    st.markdown("#### Remembered merchant categories")
    st.caption(
        "These rules belong only to your account. Editing or deleting a rule affects future imports only "
        "and does not automatically change historical transactions."
    )
    merchant_rules = None
    try:
        merchant_response = requests.get(
            f"{BASE_URL}/merchant-rules",
            headers=auth_headers(),
            timeout=REQUEST_TIMEOUT,
        )
        if merchant_response.status_code == 200:
            merchant_rules = merchant_response.json()
        elif merchant_response.status_code == 401:
            handle_unauthorized(merchant_response)
        elif merchant_response.status_code == 404:
            st.warning("The connected API does not provide merchant-rule settings.")
        else:
            st.error(response_detail(merchant_response, "Merchant rules could not be loaded."))
    except Exception:
        st.error("Could not reach the merchant-rule service. No merchant rules were changed.")
    if merchant_rules:
        if not category_options:
            st.info("Supported categories are unavailable; reload when the API is ready.")
        for rule in merchant_rules:
            rule_id = rule.get("id")
            if rule_id is None:
                continue
            safe_merchant = html_escape(str(rule.get("merchant") or "Merchant"))
            with st.container(border=True):
                merchant_col, cat_col = st.columns([1.4, 1.6])
                merchant_col.markdown(f"**{safe_merchant}**")
                choices = list(category_options)
                current_category = rule.get("category")
                if current_category and current_category not in choices:
                    choices = [current_category] + choices
                selected_rule_category = cat_col.selectbox(
                    "Category",
                    choices,
                    index=choices.index(current_category) if current_category in choices else 0,
                    key=f"merchant_rule_category_{rule_id}",
                    label_visibility="collapsed",
                    disabled=not choices,
                )
                save_col, confirm_col, delete_col = st.columns([1, 1.5, 1])
                if save_col.button(
                    "Save",
                    key=f"merchant_rule_save_{rule_id}",
                    use_container_width=True,
                    disabled=not choices,
                ):
                    try:
                        updated = requests.put(
                            f"{BASE_URL}/merchant-rules/{rule_id}",
                            json={"category": selected_rule_category},
                            headers=auth_headers(),
                            timeout=REQUEST_TIMEOUT,
                        )
                        if updated.status_code == 200:
                            st.session_state.action_notice = (
                                "Merchant rule updated. It will apply to future imports only; historical transactions were not changed."
                            )
                            st.rerun()
                        elif updated.status_code == 401:
                            handle_unauthorized(updated)
                        else:
                            st.error(response_detail(updated, "Merchant rule could not be updated."))
                    except Exception:
                        st.error("Could not reach the merchant-rule service. The rule was not changed.")
                confirm_delete = confirm_col.checkbox(
                    "Confirm delete",
                    key=f"merchant_rule_confirm_delete_{rule_id}",
                )
                if delete_col.button(
                    "Delete",
                    key=f"merchant_rule_delete_{rule_id}",
                    use_container_width=True,
                    disabled=not confirm_delete,
                ):
                    try:
                        deleted = requests.delete(
                            f"{BASE_URL}/merchant-rules/{rule_id}",
                            headers=auth_headers(),
                            timeout=REQUEST_TIMEOUT,
                        )
                        if deleted.status_code == 200:
                            st.session_state.pop(f"merchant_rule_category_{rule_id}", None)
                            st.session_state.pop(f"merchant_rule_confirm_delete_{rule_id}", None)
                            st.session_state.action_notice = (
                                "Merchant rule deleted. Historical transactions were not changed."
                            )
                            st.rerun()
                        elif deleted.status_code == 401:
                            handle_unauthorized(deleted)
                        else:
                            st.error(response_detail(deleted, "Merchant rule could not be deleted."))
                    except Exception:
                        st.error("Could not reach the merchant-rule service. The rule was not deleted.")
    elif merchant_rules is not None:
        st.caption(
            "No remembered merchant categories yet. Assign a transaction category in Transactions and "
            "select 'Remember this merchant for future transactions' to create one."
        )
    with st.container(key="settings_delete_controls"):
        left, right = st.columns(2)
        with left:
            st.markdown("#### Delete transactions")
            st.warning("This permanently removes all transactions for your account.")
            if st.checkbox("Confirm deletion of all my transactions", key="confirm_txn") and st.button("Delete all transactions", key="del_txn", type="primary"):
                try:
                    response = requests.delete(f"{BASE_URL}/delete-transactions", headers=auth_headers(), timeout=REQUEST_TIMEOUT)
                    if response.status_code == 200:
                        st.session_state.action_notice = "All transactions deleted."
                        st.session_state.upload_notice = None
                        st.rerun()
                    elif response.status_code == 401: handle_unauthorized(response)
                    else: st.error(response_detail(response, "Deletion failed."))
                except Exception: st.error("The transaction service could not be reached.")
        with right:
            st.markdown("#### Delete account")
            st.error("This permanently deletes your account and its data; this action cannot be undone.")
            confirm_account_deletion = st.checkbox(
                "Confirm permanent account deletion",
                key="confirm_acct",
            )
            delete_account_password = st.text_input(
                "Confirm with your current password",
                type="password",
                key="delete_account_password",
                disabled=not confirm_account_deletion,
            )
            if confirm_account_deletion and st.button(
                "Delete my account",
                key="del_acct",
                type="primary",
            ):
                if not delete_account_password:
                    st.error("Enter your current password to confirm account deletion.")
                else:
                    try:
                        response = requests.delete(
                            f"{BASE_URL}/delete-account",
                            headers=auth_headers(),
                            json={"password": delete_account_password},
                            timeout=REQUEST_TIMEOUT,
                        )
                        if response.status_code == 200:
                            reset_session()
                            st.session_state["_clear_dashboard_widget_state"] = True
                            st.success("Account deleted.")
                            st.rerun()
                        elif response.status_code == 401:
                            handle_unauthorized(response)
                        else:
                            st.error(response_detail(response, "Deletion failed."))
                    except Exception:
                        st.error("The account service could not be reached.")

elif page == "Research":
    st.caption("All scores on this page use synthetic examples only. They do not describe your transactions or establish real-world accuracy.")
    evaluation = research_evaluation.get("categorization", {})
    if evaluation.get("evaluation_size", 0) > 0:
        st.subheader("Categorization · synthetic holdout")
        st.caption(f"{evaluation.get('dataset_size')} examples · {evaluation.get('evaluation_label', '')} {evaluation.get('methodology', '')}")
        method_names = {"keyword_rules_baseline": "Keyword rules", "multinomial_naive_bayes": "Multinomial Naive Bayes"}
        rows = [{"Method": method_names.get(name, name), "Accuracy": metrics.get("accuracy"), "Macro precision": metrics.get("precision_macro"), "Macro recall": metrics.get("recall_macro"), "Macro F1": metrics.get("f1_macro"), "Examples": metrics.get("sample_count")} for name, metrics in evaluation.get("methods", {}).items()]
        if rows: st.dataframe(pd.DataFrame(rows), use_container_width=True, hide_index=True)
        independent = evaluation.get("independent_synthetic_holdout", {})
        if independent.get("evaluation_size", 0):
            st.markdown("#### Independently authored synthetic challenge set")
            st.caption(f"{independent['evaluation_size']} manually labeled examples. {independent.get('methodology', '')}")
            st.dataframe(pd.DataFrame([{"Method": method_names.get(name, name), "Accuracy": m.get("accuracy"), "Macro precision": m.get("precision_macro"), "Macro recall": m.get("recall_macro"), "Macro F1": m.get("f1_macro"), "Examples": m.get("sample_count")} for name, m in independent.get("methods", {}).items()]), use_container_width=True, hide_index=True)
        with st.expander("Methodology and limits"):
            st.write(evaluation.get("limitations", ""))
    else:
        st.info("Synthetic categorization evaluation metrics are unavailable.")
    anomaly_evaluation = research_evaluation.get("anomaly_detection", {})
    if anomaly_evaluation.get("evaluation_size", 0) and anomaly_evaluation.get("f1") is not None:
        st.subheader("Unusual-spending detection · synthetic scenarios")
        st.caption(anomaly_evaluation.get("methodology", ""))
        metric_cols = st.columns(4)
        for col, label, key in zip(metric_cols, ("Precision", "Recall", "F1", "Accuracy"), ("precision", "recall", "f1", "accuracy")):
            col.metric(label, f"{anomaly_evaluation[key]:.1%}")
        st.caption(f"Confusion counts: {anomaly_evaluation.get('confusion_matrix')}. {anomaly_evaluation.get('limitations', '')}")
        with st.expander("Synthetic anomaly cases"):
            st.dataframe(pd.DataFrame(anomaly_evaluation.get("cases", [])), use_container_width=True, hide_index=True)
    else:
        st.info("Synthetic anomaly evaluation metrics are unavailable.")

elif page == "Admin Portal":
    st.caption("Read-only system administration. Every view is protected by server-side administrator authorization.")
    admin_view = st.radio("Admin Portal", ["Overview", "User Management"], horizontal=True, key="admin_portal_view")
    if admin_view == "Overview":
        admin_data = safe_get("admin/overview", {})
        if admin_data:
            st.caption("System totals only; no individual transaction details are exposed.")
            metrics = st.columns(4)
            metrics[0].metric("Users", f"{int(admin_data.get('total_users', 0)):,}")
            metrics[1].metric("Active users", f"{int(admin_data.get('active_users', 0)):,}")
            metrics[2].metric("Inactive users", f"{int(admin_data.get('inactive_users', 0)):,}")
            metrics[3].metric("Transactions", f"{int(admin_data.get('total_transactions', 0)):,}")
            st.caption(f"Administrator accounts: {int(admin_data.get('admin_users', 0)):,}")
        else:
            st.error("Administrator overview is unavailable; the API response was not successful.")
    else:
        user_search = st.text_input("Search users by name or email", key="admin_user_search")
        admin_limit = st.selectbox("Rows per page", [10, 25, 50, 100], index=1, key="admin_user_page_size")
        admin_page = st.number_input("Page", min_value=1, value=1, step=1, key="admin_user_page")
        users_payload = safe_get(
            "admin/users",
            {},
            params={"search": user_search, "limit": admin_limit, "offset": (int(admin_page) - 1) * admin_limit},
        )
        if users_payload and isinstance(users_payload.get("users"), list):
            user_rows = users_payload["users"]
            st.caption(f"{int(users_payload.get('total', 0)):,} matching account(s). User listing is read-only.")
            if user_rows:
                st.dataframe(
                    pd.DataFrame(user_rows).rename(columns={
                        "id": "ID", "name": "Name", "email": "Email",
                        "role": "Role", "is_active": "Active",
                    }),
                    use_container_width=True,
                    hide_index=True,
                )
            else:
                st.info("No users match this search.")
        else:
            st.error("User management data is unavailable; the API response was not successful.")

st.markdown("---")
if account_currency == "INR":
    st.caption("Expense Intelligence · imported transaction data · confirmed INR account currency · no conversion performed")
else:
    st.caption("Expense Intelligence · imported transaction data · currency not identified unless confirmed or provided by the statement")

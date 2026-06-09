import streamlit as st
import yfinance as yf
import pandas as pd
import plotly.graph_objects as go
import plotly.express as px
from datetime import datetime, timedelta
from openai import OpenAI
import pdfplumber
import io
import requests
import feedparser
import urllib.parse
import smtplib
import ssl
from email.mime.multipart import MIMEMultipart
from email.mime.text import MIMEText

st.set_page_config(page_title="국내 주식 대시보드", page_icon="📈", layout="wide")

# ── 종목 정보 ──────────────────────────────────────────────
STOCKS = {
    "삼성전자": "005930.KS",
    "SK하이닉스": "000660.KS",
    "NAVER": "035420.KS",
    "카카오": "035720.KS",
    "LG에너지솔루션": "373220.KS",
    "현대차": "005380.KS",
    "셀트리온": "068270.KS",
    "POSCO홀딩스": "005490.KS",
    "KB금융": "105560.KS",
    "삼성바이오로직스": "207940.KS",
}

# corpcode.csv 로드 (stock_code 기준으로 매핑)
STOCK_CODES = {
    "삼성전자":      "005930",
    "SK하이닉스":    "000660",
    "NAVER":        "035420",
    "카카오":        "035720",
    "LG에너지솔루션": "373220",
    "현대차":        "005380",
    "셀트리온":      "068270",
    "POSCO홀딩스":   "005490",
    "KB금융":        "105560",
    "삼성바이오로직스": "207940",
}

@st.cache_data
def load_corp_codes():
    try:
        df = pd.read_csv("corpcode.csv", dtype=str, encoding="utf-8")
        # stock_code 컬럼으로 역방향 매핑: 종목명 → corp_code
        sc_to_corp = dict(zip(df["stock_code"].str.strip(), df["corp_code"].str.strip()))
        result = {}
        for name, sc in STOCK_CODES.items():
            if sc in sc_to_corp:
                result[name] = sc_to_corp[sc]
        return result
    except Exception as e:
        # fallback: 하드코딩 값
        return {
            "삼성전자":       "00126380",
            "SK하이닉스":     "00164779",
            "NAVER":         "00266961",
            "카카오":         "00258801",
            "LG에너지솔루션":  "01515323",
            "현대차":         "00164742",
            "셀트리온":       "00413046",
            "POSCO홀딩스":    "00155319",
            "KB금융":         "00688996",
            "삼성바이오로직스": "00877059",
        }

CORP_CODES = load_corp_codes()

# ── 사이드바 ──────────────────────────────────────────────
with st.sidebar:
    st.header("⚙️ 설정")

    st.subheader("🤖 OpenAI API")
    api_key_input = st.text_input("OpenAI API Key", type="password", placeholder="sk-...")
    if api_key_input:
        st.success("OpenAI 키 입력됨")
    else:
        st.warning("챗봇 사용 시 필요")

    st.divider()

    st.subheader("📋 OpenDart API")
    dart_key_input = st.text_input("OpenDart API Key", type="password", placeholder="Dart API Key")
    if dart_key_input:
        st.success("Dart 키 입력됨")
    else:
        st.warning("공시 조회 시 필요")

    st.divider()

    st.subheader("📧 이메일 설정")
    smtp_sender = st.text_input("발신 Gmail 계정", placeholder="your@gmail.com", key="smtp_sender")
    smtp_password = st.text_input("앱 비밀번호", type="password", placeholder="xxxx xxxx xxxx xxxx", key="smtp_password",
                                   help="Gmail → 계정 → 보안 → 앱 비밀번호에서 생성")
    smtp_receiver = st.text_input("수신 이메일", placeholder="receiver@email.com", key="smtp_receiver")
    if smtp_sender and smtp_password and smtp_receiver:
        st.success("이메일 설정 완료")
    else:
        st.warning("보고서 발송 시 필요")

    st.divider()

    st.subheader("📅 조회 기간")
    period_options = {"1개월": "1mo", "3개월": "3mo", "6개월": "6mo", "1년": "1y", "2년": "2y"}
    selected_period_label = st.selectbox("조회 기간", list(period_options.keys()), index=2)
    selected_period = period_options[selected_period_label]

    selected_stocks = st.multiselect(
        "종목 선택 (차트용)",
        list(STOCKS.keys()),
        default=["삼성전자", "SK하이닉스", "NAVER"],
    )

    if st.button("🔄 전체 새로고침", use_container_width=True):
        st.cache_data.clear()
        st.rerun()

# ── 주식 데이터 함수 ───────────────────────────────────────
@st.cache_data(ttl=300)
def fetch_all_quotes():
    rows = []
    for name, ticker in STOCKS.items():
        try:
            info = yf.Ticker(ticker).fast_info
            rows.append({
                "종목명": name,
                "티커": ticker,
                "현재가 (₩)": int(info.last_price) if info.last_price else None,
                "전일 종가 (₩)": int(info.previous_close) if info.previous_close else None,
                "52주 최고 (₩)": int(info.year_high) if info.year_high else None,
                "52주 최저 (₩)": int(info.year_low) if info.year_low else None,
                "시가총액 (억)": int(info.market_cap / 1e8) if info.market_cap else None,
            })
        except Exception:
            rows.append({"종목명": name, "티커": ticker})
    df = pd.DataFrame(rows)
    if "현재가 (₩)" in df.columns and "전일 종가 (₩)" in df.columns:
        df["등락률 (%)"] = (
            (df["현재가 (₩)"] - df["전일 종가 (₩)"]) / df["전일 종가 (₩)"] * 100
        ).round(2)
    return df

@st.cache_data(ttl=300)
def fetch_history(ticker, period):
    return yf.Ticker(ticker).history(period=period)

# ── 뉴스 함수 ──────────────────────────────────────────────
@st.cache_data(ttl=600)
def fetch_news(company_name: str, max_items: int = 10):
    """Google News RSS로 기업 뉴스 수집"""
    query = urllib.parse.quote(company_name)
    url = f"https://news.google.com/rss/search?q={query}+주식&hl=ko&gl=KR&ceid=KR:ko"
    try:
        feed = feedparser.parse(url)
        items = []
        for entry in feed.entries[:max_items]:
            pub = entry.get("published", "")
            try:
                pub_dt = datetime(*entry.published_parsed[:6]).strftime("%Y-%m-%d %H:%M")
            except Exception:
                pub_dt = pub[:16] if pub else "-"
            items.append({
                "제목": entry.get("title", "").split(" - ")[0].strip(),
                "언론사": entry.get("source", {}).get("title", "-") if hasattr(entry.get("source", {}), "get") else "-",
                "날짜": pub_dt,
                "링크": entry.get("link", ""),
            })
        return items
    except Exception as e:
        return []

def news_to_context(news_list: list, company: str) -> str:
    if not news_list:
        return f"{company} 관련 뉴스를 가져오지 못했습니다."
    lines = [f"[{company} 최신 뉴스]"]
    for i, n in enumerate(news_list, 1):
        lines.append(f"{i}. [{n['날짜']}] {n['제목']} ({n['언론사']})")
    return "\n".join(lines)

# ── OpenDart 함수 ──────────────────────────────────────────
@st.cache_data(ttl=1800)
def fetch_dart_disclosures(corp_code: str, dart_key: str, days: int = 30, pblntf_ty: str = "A") -> pd.DataFrame:
    """OpenDart 공시 목록 조회"""
    end_dt = datetime.now().strftime("%Y%m%d")
    start_dt = (datetime.now() - timedelta(days=days)).strftime("%Y%m%d")
    url = "https://opendart.fss.or.kr/api/list.json"
    params = {
        "crtfc_key": dart_key,
        "corp_code": corp_code,
        "bgn_de": start_dt,
        "end_de": end_dt,
        "pblntf_ty": pblntf_ty,
        "page_no": 1,
        "page_count": 20,
    }
    try:
        resp = requests.get(url, params=params, timeout=10)
        data = resp.json()
        if data.get("status") != "000":
            return pd.DataFrame(), data.get("message", "오류 발생")
        items = data.get("list", [])
        if not items:
            return pd.DataFrame(), "조회된 공시가 없습니다."
        rows = []
        for item in items:
            rows.append({
                "공시일": item.get("rcept_dt", ""),
                "공시 제목": item.get("report_nm", ""),
                "공시 유형": item.get("pblntf_ty", ""),
                "제출인": item.get("flr_nm", ""),
                "접수번호": item.get("rcept_no", ""),
                "링크": f"https://dart.fss.or.kr/dsaf001/main.do?rcpNo={item.get('rcept_no','')}",
            })
        return pd.DataFrame(rows), "success"
    except Exception as e:
        return pd.DataFrame(), str(e)

@st.cache_data(ttl=1800)
def fetch_dart_company_info(corp_code: str, dart_key: str) -> dict:
    """OpenDart 기업 개황 조회"""
    url = "https://opendart.fss.or.kr/api/company.json"
    params = {"crtfc_key": dart_key, "corp_code": corp_code}
    try:
        resp = requests.get(url, params=params, timeout=10)
        data = resp.json()
        if data.get("status") != "000":
            return {}
        return data
    except Exception:
        return {}

# ── GPT 헬퍼 ──────────────────────────────────────────────
def build_stock_context(df: pd.DataFrame) -> str:
    lines = [f"[기준일: {datetime.now().strftime('%Y-%m-%d %H:%M')}]"]
    for _, row in df.iterrows():
        price  = f"{int(row['현재가 (₩)']):,}원" if pd.notna(row.get("현재가 (₩)")) else "N/A"
        change = f"{row['등락률 (%)']:+.2f}%" if pd.notna(row.get("등락률 (%)")) else "N/A"
        cap    = f"{int(row['시가총액 (억)']):,}억원" if pd.notna(row.get("시가총액 (억)")) else "N/A"
        h52    = f"{int(row['52주 최고 (₩)']):,}원" if pd.notna(row.get("52주 최고 (₩)")) else "N/A"
        l52    = f"{int(row['52주 최저 (₩)']):,}원" if pd.notna(row.get("52주 최저 (₩)")) else "N/A"
        lines.append(f"- {row['종목명']} ({row['티커']}): 현재가 {price}, 등락률 {change}, 시가총액 {cap}, 52주최고 {h52}, 52주최저 {l52}")
    return "\n".join(lines)

def extract_pdf_text(uploaded_file) -> str:
    MAX_PAGES, MAX_CHARS = 50, 60000
    text_parts = []
    with pdfplumber.open(io.BytesIO(uploaded_file.read())) as pdf:
        total = len(pdf.pages)
        for i, page in enumerate(pdf.pages[:MAX_PAGES]):
            t = page.extract_text() or ""
            if t.strip():
                text_parts.append(f"[{i+1}페이지]\n{t.strip()}")
        note = f"\n\n(총 {total}p 중 {min(total,MAX_PAGES)}p 추출)" if total > MAX_PAGES else ""
    full = "\n\n".join(text_parts) + note
    if len(full) > MAX_CHARS:
        full = full[:MAX_CHARS] + f"\n\n...(이하 생략, 전체 {len(full):,}자)"
    return full

# ── 보고서 생성 함수 ───────────────────────────────────────
def generate_report_html(
    quote_df: pd.DataFrame,
    selected_companies: list,
    news_map: dict,
    openai_key: str,
    include_ai_summary: bool,
) -> str:
    """주식 데이터 + 뉴스 기반 HTML 보고서 생성"""
    now_str = datetime.now().strftime("%Y년 %m월 %d일 %H:%M")

    # ── AI 요약 생성 ──
    ai_summary_html = ""
    if include_ai_summary and openai_key:
        try:
            client = OpenAI(api_key=openai_key)
            stock_lines = []
            for _, row in quote_df[quote_df["종목명"].isin(selected_companies)].iterrows():
                price  = f"{int(row['현재가 (₩)']):,}원" if pd.notna(row.get("현재가 (₩)")) else "N/A"
                change = f"{row['등락률 (%)']:+.2f}%" if pd.notna(row.get("등락률 (%)")) else "N/A"
                stock_lines.append(f"- {row['종목명']}: {price} ({change})")
            news_lines = []
            for company, items in news_map.items():
                if company in selected_companies:
                    for item in items[:3]:
                        news_lines.append(f"- [{company}] {item['제목']} ({item['날짜']})")
            prompt = f"""다음 주식 데이터와 뉴스를 바탕으로 오늘의 시장 동향을 200자 이내로 간결하게 요약해주세요.

주식 데이터:
{chr(10).join(stock_lines) or '없음'}

최신 뉴스:
{chr(10).join(news_lines) or '없음'}

한국어로, 투자 권유 없이 사실 기반으로 작성하세요."""
            resp = client.chat.completions.create(
                model="gpt-4o-mini",
                messages=[{"role": "user", "content": prompt}],
                temperature=0.3,
                max_tokens=400,
            )
            summary_text = resp.choices[0].message.content.strip()
            ai_summary_html = f"""
            <div class="section">
                <h2>🤖 AI 시장 요약</h2>
                <div class="ai-box">{summary_text}</div>
            </div>"""
        except Exception as e:
            ai_summary_html = f'<div class="section"><h2>🤖 AI 요약</h2><p style="color:red;">생성 실패: {e}</p></div>'

    # ── 주식 테이블 HTML ──
    stock_rows = ""
    for _, row in quote_df[quote_df["종목명"].isin(selected_companies)].iterrows():
        price   = f"{int(row['현재가 (₩)']):,}" if pd.notna(row.get("현재가 (₩)")) else "-"
        prev    = f"{int(row['전일 종가 (₩)']):,}" if pd.notna(row.get("전일 종가 (₩)")) else "-"
        change  = row.get("등락률 (%)")
        cap     = f"{int(row['시가총액 (억)']):,}" if pd.notna(row.get("시가총액 (억)")) else "-"
        h52     = f"{int(row['52주 최고 (₩)']):,}" if pd.notna(row.get("52주 최고 (₩)")) else "-"
        l52     = f"{int(row['52주 최저 (₩)']):,}" if pd.notna(row.get("52주 최저 (₩)")) else "-"
        if pd.notna(change):
            color = "#d32f2f" if change > 0 else ("#1565c0" if change < 0 else "#555")
            change_html = f'<span style="color:{color};font-weight:bold;">{change:+.2f}%</span>'
        else:
            change_html = "-"
        stock_rows += f"""
            <tr>
                <td><strong>{row['종목명']}</strong></td>
                <td>{row['티커']}</td>
                <td style="text-align:right;">{price}</td>
                <td style="text-align:right;">{prev}</td>
                <td style="text-align:center;">{change_html}</td>
                <td style="text-align:right;">{cap}</td>
                <td style="text-align:right;">{h52}</td>
                <td style="text-align:right;">{l52}</td>
            </tr>"""

    # ── 뉴스 섹션 HTML ──
    news_html_parts = ""
    for company in selected_companies:
        items = news_map.get(company, [])
        if not items:
            continue
        news_items_html = ""
        for item in items[:5]:
            news_items_html += f"""
                <li>
                    <a href="{item['링크']}" style="color:#1a73e8;text-decoration:none;">
                        {item['제목']}
                    </a>
                    <span style="color:#888;font-size:12px;"> — {item['언론사']} · {item['날짜']}</span>
                </li>"""
        news_html_parts += f"""
            <div class="company-news">
                <h3 style="color:#333;border-left:4px solid #1a73e8;padding-left:10px;">{company}</h3>
                <ul style="line-height:2;">{news_items_html}</ul>
            </div>"""

    news_section_html = f"""
        <div class="section">
            <h2>📰 기업별 최신 뉴스</h2>
            {news_html_parts if news_html_parts else '<p>수집된 뉴스가 없습니다. 뉴스 탭에서 먼저 뉴스를 조회해주세요.</p>'}
        </div>""" if news_html_parts else ""

    # ── 전체 HTML ──
    html = f"""<!DOCTYPE html>
<html lang="ko">
<head>
<meta charset="UTF-8">
<meta name="viewport" content="width=device-width, initial-scale=1.0">
<title>주식 리포트 — {now_str}</title>
<style>
  body {{ font-family: 'Malgun Gothic', '맑은 고딕', Arial, sans-serif; margin:0; padding:0; background:#f5f5f5; color:#333; }}
  .container {{ max-width:900px; margin:0 auto; background:#fff; }}
  .header {{ background:linear-gradient(135deg,#1a237e,#1565c0); color:#fff; padding:32px 40px; }}
  .header h1 {{ margin:0 0 6px; font-size:26px; }}
  .header p {{ margin:0; opacity:.8; font-size:14px; }}
  .section {{ padding:28px 40px; border-bottom:1px solid #eee; }}
  .section h2 {{ color:#1a237e; margin-bottom:16px; font-size:18px; }}
  table {{ width:100%; border-collapse:collapse; font-size:13px; }}
  th {{ background:#1a237e; color:#fff; padding:10px 8px; text-align:center; }}
  td {{ padding:9px 8px; border-bottom:1px solid #f0f0f0; }}
  tr:hover td {{ background:#f9f9f9; }}
  .ai-box {{ background:#e8f0fe; border-left:4px solid #1a73e8; padding:16px 20px; border-radius:4px; line-height:1.8; }}
  .company-news {{ margin-bottom:20px; }}
  .footer {{ background:#f5f5f5; padding:20px 40px; text-align:center; font-size:12px; color:#888; }}
</style>
</head>
<body>
<div class="container">
  <div class="header">
    <h1>📈 국내 주식 리포트</h1>
    <p>생성일시: {now_str} &nbsp;|&nbsp; 대상 종목: {', '.join(selected_companies)}</p>
  </div>

  {ai_summary_html}

  <div class="section">
    <h2>📊 주요 종목 현황</h2>
    <table>
      <thead>
        <tr>
          <th>종목명</th><th>티커</th><th>현재가(₩)</th><th>전일종가(₩)</th>
          <th>등락률</th><th>시가총액(억)</th><th>52주최고(₩)</th><th>52주최저(₩)</th>
        </tr>
      </thead>
      <tbody>{stock_rows}</tbody>
    </table>
  </div>

  {news_section_html}

  <div class="footer">
    본 리포트는 자동 생성된 정보 제공 목적의 자료이며, 투자 권유가 아닙니다.<br>
    데이터 출처: Yahoo Finance · Google News RSS
  </div>
</div>
</body>
</html>"""
    return html


def send_report_email(
    sender: str,
    password: str,
    receiver: str,
    subject: str,
    html_body: str,
) -> tuple[bool, str]:
    """Gmail SMTP로 HTML 보고서 발송"""
    try:
        msg = MIMEMultipart("alternative")
        msg["Subject"] = subject
        msg["From"] = sender
        msg["To"] = receiver
        msg.attach(MIMEText(html_body, "html", "utf-8"))

        context = ssl.create_default_context()
        with smtplib.SMTP_SSL("smtp.gmail.com", 465, context=context) as server:
            server.login(sender, password)
            server.sendmail(sender, receiver, msg.as_string())
        return True, "발송 성공"
    except smtplib.SMTPAuthenticationError:
        return False, "인증 실패: Gmail 계정 또는 앱 비밀번호를 확인해주세요."
    except smtplib.SMTPRecipientsRefused:
        return False, "수신 주소가 올바르지 않습니다."
    except Exception as e:
        return False, str(e)


SYSTEM_PROMPT = """당신은 한국 주식·뉴스·공시 분석 전문 AI 어시스턴트입니다.
아래 제공된 데이터를 바탕으로 사용자 질문에 답변하세요.

규칙:
- 제공된 데이터 외 정보는 추측하지 말고 모른다고 답하세요.
- 주식 숫자는 콤마 구분 및 단위(원, %, 억)를 포함해 표현하세요.
- 투자 권유나 매수/매도 추천은 하지 않습니다.
- 간결하고 명확하게 한국어로 답변하세요.

=== 주식 데이터 ===
{stock_context}

{news_section}

{dart_section}

{pdf_section}"""

# ── 메인 UI ───────────────────────────────────────────────
st.title("📈 국내 주식 대시보드")
st.markdown("KOSPI 주요 종목 10개의 실시간 데이터 · 뉴스 · 공시를 확인하세요.")

tab_dashboard, tab_news, tab_dart, tab_report, tab_chat = st.tabs([
    "📊 대시보드", "📰 뉴스", "📋 공시(DART)", "📧 보고서 발송", "🤖 AI 챗봇"
])

with st.spinner("주식 데이터 불러오는 중..."):
    quote_df = fetch_all_quotes()

# ══════════════════════════════════════════════════════════
# 탭1: 대시보드
# ══════════════════════════════════════════════════════════
with tab_dashboard:
    st.subheader("📊 전체 종목 현황")
    if not quote_df.empty and "현재가 (₩)" in quote_df.columns:
        rising  = (quote_df["등락률 (%)"] > 0).sum()
        falling = (quote_df["등락률 (%)"] < 0).sum()
        flat    = len(quote_df) - rising - falling
        c1, c2, c3 = st.columns(3)
        c1.metric("📈 상승", f"{rising}종목")
        c2.metric("📉 하락", f"{falling}종목")
        c3.metric("➡️ 보합", f"{flat}종목")

        def color_change(val):
            if isinstance(val, float):
                return "color: red" if val > 0 else ("color: blue" if val < 0 else "color: gray")
            return ""

        styled = (
            quote_df.style
            .map(color_change, subset=["등락률 (%)"])
            .format({
                "현재가 (₩)": "{:,.0f}", "전일 종가 (₩)": "{:,.0f}",
                "52주 최고 (₩)": "{:,.0f}", "52주 최저 (₩)": "{:,.0f}",
                "시가총액 (억)": "{:,.0f}", "등락률 (%)": "{:+.2f}%",
            }, na_rep="-")
        )
        st.dataframe(styled, use_container_width=True, hide_index=True)

        st.subheader("📉 등락률 비교")
        fig_bar = px.bar(
            quote_df.dropna(subset=["등락률 (%)"]),
            x="종목명", y="등락률 (%)",
            color="등락률 (%)",
            color_continuous_scale=["#2962FF", "#FFFFFF", "#D50000"],
            color_continuous_midpoint=0,
            text="등락률 (%)",
        )
        fig_bar.update_traces(texttemplate="%{text:+.2f}%", textposition="outside")
        fig_bar.update_layout(showlegend=False, height=400, coloraxis_showscale=False)
        st.plotly_chart(fig_bar, use_container_width=True)

    st.subheader("📈 주가 추이")
    if selected_stocks:
        with st.spinner("차트 데이터 불러오는 중..."):
            fig_line = go.Figure()
            for name in selected_stocks:
                hist = fetch_history(STOCKS[name], selected_period)
                if hist.empty:
                    continue
                base = hist["Close"].iloc[0]
                normalized = (hist["Close"] / base - 1) * 100
                fig_line.add_trace(go.Scatter(x=hist.index, y=normalized, name=name, mode="lines"))
            fig_line.update_layout(
                title=f"기준일 대비 수익률 (%) — {selected_period_label}",
                xaxis_title="날짜", yaxis_title="수익률 (%)",
                height=500, hovermode="x unified",
            )
            fig_line.add_hline(y=0, line_dash="dash", line_color="gray", opacity=0.5)
            st.plotly_chart(fig_line, use_container_width=True)
    else:
        st.info("사이드바에서 종목을 선택하세요.")

    st.subheader("🕯️ 개별 종목 캔들 차트")
    candle_stock = st.selectbox("종목 선택", list(STOCKS.keys()), key="candle_sel")
    with st.spinner("캔들 데이터 불러오는 중..."):
        hist = fetch_history(STOCKS[candle_stock], selected_period)
    if not hist.empty:
        fig_candle = go.Figure(go.Candlestick(
            x=hist.index, open=hist["Open"], high=hist["High"],
            low=hist["Low"], close=hist["Close"],
            increasing_line_color="red", decreasing_line_color="blue",
        ))
        fig_candle.update_layout(
            title=f"{candle_stock} 캔들 차트", xaxis_title="날짜", yaxis_title="가격 (₩)",
            height=500, xaxis_rangeslider_visible=False,
        )
        st.plotly_chart(fig_candle, use_container_width=True)
        fig_vol = px.bar(hist, x=hist.index, y="Volume",
                         title=f"{candle_stock} 거래량", labels={"Volume": "거래량", "x": "날짜"})
        fig_vol.update_layout(height=250)
        st.plotly_chart(fig_vol, use_container_width=True)

    st.caption(f"데이터 출처: Yahoo Finance | 갱신: {datetime.now().strftime('%Y-%m-%d %H:%M:%S')} | TTL 5분")

# ══════════════════════════════════════════════════════════
# 탭2: 뉴스
# ══════════════════════════════════════════════════════════
with tab_news:
    st.subheader("📰 기업 뉴스")
    st.markdown("Google News RSS 기반으로 각 기업의 최신 뉴스를 수집합니다.")

    news_col1, news_col2 = st.columns([2, 1])
    with news_col1:
        news_company = st.selectbox("뉴스 조회 종목", list(STOCKS.keys()), key="news_sel")
    with news_col2:
        news_count = st.slider("뉴스 수", 5, 20, 10, key="news_count")

    col_fetch, col_all = st.columns([1, 1])
    with col_fetch:
        fetch_news_btn = st.button("🔍 뉴스 가져오기", use_container_width=True, key="fetch_news_btn")
    with col_all:
        fetch_all_news_btn = st.button("📋 전체 종목 뉴스", use_container_width=True, key="fetch_all_news_btn")

    # 단일 종목 뉴스
    if fetch_news_btn:
        with st.spinner(f"{news_company} 뉴스 수집 중..."):
            news_items = fetch_news(news_company, news_count)
        st.session_state[f"news_{news_company}"] = news_items

    if f"news_{news_company}" in st.session_state:
        items = st.session_state[f"news_{news_company}"]
        if items:
            st.markdown(f"### {news_company} 최신 뉴스 ({len(items)}건)")
            for item in items:
                with st.container():
                    c1, c2 = st.columns([5, 1])
                    with c1:
                        st.markdown(f"**[{item['제목']}]({item['링크']})**")
                        st.caption(f"🗞️ {item['언론사']} · 🕐 {item['날짜']}")
                    st.divider()
            # 챗봇 컨텍스트용 저장
            st.session_state["latest_news_context"] = news_to_context(items, news_company)
            st.session_state["latest_news_company"] = news_company
        else:
            st.warning("뉴스를 가져오지 못했습니다. 잠시 후 다시 시도해주세요.")

    # 전체 종목 뉴스 (헤드라인만)
    if fetch_all_news_btn:
        st.markdown("### 전체 종목 헤드라인 뉴스")
        for company in STOCKS.keys():
            with st.spinner(f"{company} 뉴스 수집 중..."):
                items = fetch_news(company, 3)
            if items:
                with st.expander(f"**{company}** — {items[0]['제목'][:40]}...", expanded=False):
                    for item in items:
                        st.markdown(f"- **[{item['제목']}]({item['링크']})** — {item['날짜']}")
            else:
                with st.expander(f"**{company}** — 뉴스 없음", expanded=False):
                    st.write("수집된 뉴스가 없습니다.")

# ══════════════════════════════════════════════════════════
# 탭3: 공시(DART)
# ══════════════════════════════════════════════════════════
with tab_dart:
    st.subheader("📋 OpenDart 공시 정보")

    if not dart_key_input:
        st.warning("사이드바에 OpenDart API 키를 입력해주세요. ([발급받기](https://opendart.fss.or.kr/uss/umt/EgovMberInsertView.do))")
    else:
        dart_col1, dart_col2, dart_col3 = st.columns([2, 1, 1])
        with dart_col1:
            dart_company = st.selectbox("공시 조회 종목", list(STOCKS.keys()), key="dart_sel")
        with dart_col2:
            dart_days = st.selectbox("조회 기간", [7, 14, 30, 60, 90], index=2, key="dart_days")
        with dart_col3:
            dart_type_map = {
                "정기공시(A)": "A", "주요사항보고(B)": "B",
                "발행공시(C)": "C", "지분공시(D)": "D",
                "기타공시(E)": "E", "외부감사(F)": "F",
                "전체": "",
            }
            dart_type_label = st.selectbox("공시 유형", list(dart_type_map.keys()), key="dart_type")
            dart_type = dart_type_map[dart_type_label]

        corp_code = CORP_CODES.get(dart_company, "")

        col_info, col_disc = st.columns(2)
        with col_info:
            if st.button("🏢 기업 개황 조회", use_container_width=True, key="dart_info_btn"):
                if not corp_code:
                    st.error("corp_code를 찾을 수 없습니다.")
                else:
                    with st.spinner("기업 정보 조회 중..."):
                        info = fetch_dart_company_info(corp_code, dart_key_input)
                    st.session_state["dart_company_info"] = info
                    st.session_state["dart_company_name"] = dart_company

        with col_disc:
            if st.button("📄 공시 목록 조회", use_container_width=True, key="dart_disc_btn"):
                if not corp_code:
                    st.error("corp_code를 찾을 수 없습니다.")
                else:
                    with st.spinner("공시 목록 조회 중..."):
                        disc_df, msg = fetch_dart_disclosures(corp_code, dart_key_input, dart_days, dart_type)
                    st.session_state["dart_disc_df"] = disc_df
                    st.session_state["dart_disc_msg"] = msg
                    st.session_state["dart_disc_company"] = dart_company

        # 기업 개황 표시
        if st.session_state.get("dart_company_info"):
            info = st.session_state["dart_company_info"]
            cname = st.session_state.get("dart_company_name", "")
            st.markdown(f"### 🏢 {cname} 기업 개황")
            field_map = {
                "corp_name": "기업명", "corp_name_eng": "영문명", "stock_name": "종목명",
                "stock_code": "종목코드", "ceo_nm": "대표이사", "corp_cls": "법인구분",
                "jurir_no": "법인등록번호", "bizr_no": "사업자등록번호",
                "adres": "주소", "hm_url": "홈페이지", "phn_no": "전화번호",
                "fax_no": "팩스", "induty_code": "업종코드", "est_dt": "설립일",
                "acc_mt": "결산월",
            }
            display = {v: info.get(k, "-") for k, v in field_map.items() if info.get(k)}
            info_df = pd.DataFrame(display.items(), columns=["항목", "내용"])
            st.dataframe(info_df, use_container_width=True, hide_index=True)

        # 공시 목록 표시
        if "dart_disc_df" in st.session_state:
            disc_df = st.session_state["dart_disc_df"]
            msg = st.session_state.get("dart_disc_msg", "")
            cname = st.session_state.get("dart_disc_company", "")

            if msg == "success" and not disc_df.empty:
                st.markdown(f"### 📄 {cname} 공시 목록 ({len(disc_df)}건, 최근 {dart_days}일)")
                # 링크 컬럼 제외한 표시용 df
                display_df = disc_df[["공시일", "공시 제목", "공시 유형", "제출인"]].copy()
                st.dataframe(display_df, use_container_width=True, hide_index=True)

                # 링크 목록
                st.markdown("**🔗 공시 원문 링크**")
                for _, row in disc_df.iterrows():
                    st.markdown(f"- [{row['공시일']} | {row['공시 제목']}]({row['링크']})")

                # 챗봇 컨텍스트 저장
                dart_ctx_lines = [f"[{cname} 최근 공시 목록]"]
                for _, row in disc_df.iterrows():
                    dart_ctx_lines.append(f"- {row['공시일']}: {row['공시 제목']} (제출: {row['제출인']})")
                st.session_state["dart_context"] = "\n".join(dart_ctx_lines)
                st.session_state["dart_context_company"] = cname
            else:
                st.info(msg if msg != "success" else "조회된 공시가 없습니다.")

        # corp_code 확인
        if corp_code:
            st.caption(f"corp_code: {corp_code}  (출처: corpcode.csv)")
        else:
            st.caption(f"⚠️ {dart_company}의 corp_code가 corpcode.csv에 없습니다.")

# ══════════════════════════════════════════════════════════
# 탭4: 보고서 발송
# ══════════════════════════════════════════════════════════
with tab_report:
    st.subheader("📧 주식·뉴스 보고서 생성 및 이메일 발송")
    st.markdown("수집된 주식 데이터와 뉴스를 기반으로 HTML 보고서를 생성하고 이메일로 발송합니다.")

    # ── 보고서 설정 ──
    col_set1, col_set2 = st.columns(2)
    with col_set1:
        report_companies = st.multiselect(
            "보고서에 포함할 종목",
            list(STOCKS.keys()),
            default=list(STOCKS.keys()),
            key="report_companies",
        )
        report_subject = st.text_input(
            "이메일 제목",
            value=f"[주식 리포트] {datetime.now().strftime('%Y-%m-%d')} 시장 동향",
            key="report_subject",
        )
    with col_set2:
        include_ai = st.toggle("🤖 AI 요약 포함 (OpenAI 키 필요)", value=True, key="include_ai")
        auto_fetch_news = st.toggle("뉴스 자동 수집 (보고서 생성 시)", value=True, key="auto_fetch_news")
        st.caption("※ 뉴스 탭에서 미리 조회한 데이터 사용 가능")

    st.divider()

    # ── 현재 수집된 뉴스 현황 ──
    cached_news_companies = [c for c in list(STOCKS.keys()) if f"news_{c}" in st.session_state]
    if cached_news_companies:
        st.info(f"📰 뉴스 캐시 보유: {', '.join(cached_news_companies)}")
    else:
        st.warning("뉴스 탭에서 뉴스를 먼저 조회하거나, '뉴스 자동 수집'을 켜세요.")

    # ── 미리보기 + 발송 버튼 ──
    col_btn1, col_btn2 = st.columns(2)
    preview_btn = col_btn1.button("👁️ 보고서 미리보기", use_container_width=True, key="preview_btn")
    send_btn    = col_btn2.button("📤 이메일 발송", use_container_width=True, type="primary", key="send_btn")

    def build_news_map(companies: list, auto_fetch: bool) -> dict:
        news_map = {}
        for company in companies:
            if f"news_{company}" in st.session_state:
                news_map[company] = st.session_state[f"news_{company}"]
            elif auto_fetch:
                items = fetch_news(company, 5)
                st.session_state[f"news_{company}"] = items
                news_map[company] = items
        return news_map

    if preview_btn or send_btn:
        if not report_companies:
            st.warning("보고서에 포함할 종목을 선택해주세요.")
            st.stop()

        with st.spinner("보고서 생성 중..."):
            news_map = build_news_map(report_companies, auto_fetch_news)
            html_report = generate_report_html(
                quote_df=quote_df,
                selected_companies=report_companies,
                news_map=news_map,
                openai_key=api_key_input if include_ai else "",
                include_ai_summary=include_ai,
            )
            st.session_state["generated_report_html"] = html_report

        if preview_btn:
            st.success("보고서 생성 완료 — 미리보기")
            st.components.v1.html(html_report, height=800, scrolling=True)

        if send_btn:
            if not smtp_sender or not smtp_password or not smtp_receiver:
                st.error("사이드바에서 발신 계정, 앱 비밀번호, 수신 이메일을 모두 입력해주세요.")
            else:
                with st.spinner(f"{smtp_receiver} 로 발송 중..."):
                    ok, msg = send_report_email(
                        sender=smtp_sender,
                        password=smtp_password,
                        receiver=smtp_receiver,
                        subject=report_subject,
                        html_body=html_report,
                    )
                if ok:
                    st.success(f"✅ 이메일이 성공적으로 발송되었습니다 → **{smtp_receiver}**")
                    st.balloons()
                else:
                    st.error(f"❌ 발송 실패: {msg}")

    # 이미 생성된 보고서가 있으면 다운로드 제공
    if st.session_state.get("generated_report_html"):
        st.download_button(
            label="⬇️ HTML 보고서 다운로드",
            data=st.session_state["generated_report_html"].encode("utf-8"),
            file_name=f"stock_report_{datetime.now().strftime('%Y%m%d_%H%M')}.html",
            mime="text/html",
            key="download_report",
        )

    st.divider()
    with st.expander("📖 Gmail 앱 비밀번호 설정 방법"):
        st.markdown("""
1. [Google 계정](https://myaccount.google.com) → **보안** 탭 이동
2. **2단계 인증** 활성화 (필수)
3. 검색창에 **'앱 비밀번호'** 검색 → 선택
4. 앱: **메일**, 기기: **Windows 컴퓨터** 선택 → **생성**
5. 표시된 **16자리 비밀번호**를 사이드바 '앱 비밀번호' 란에 입력
        """)


# ══════════════════════════════════════════════════════════
# 탭5: AI 챗봇
# ══════════════════════════════════════════════════════════
with tab_chat:
    st.subheader("🤖 AI 챗봇")
    st.markdown(
        "**주식 데이터 · 뉴스 · 공시 · PDF** 내용을 통합해 답변합니다. "
        "뉴스/공시 탭에서 먼저 데이터를 조회하면 더 정확한 답변이 가능합니다."
    )

    # 현재 로드된 컨텍스트 현황
    ctx_status = []
    if st.session_state.get("latest_news_context"):
        ctx_status.append(f"📰 뉴스: {st.session_state.get('latest_news_company','')}")
    if st.session_state.get("dart_context"):
        ctx_status.append(f"📋 공시: {st.session_state.get('dart_context_company','')}")
    if st.session_state.get("pdf_text"):
        ctx_status.append(f"📄 PDF: {st.session_state.get('pdf_filename','')}")
    if ctx_status:
        st.success("로드된 컨텍스트: " + " | ".join(ctx_status))
    else:
        st.info("주식 데이터만 활성화됨 — 뉴스/공시 탭에서 데이터를 조회하면 챗봇에 자동 반영됩니다.")

    # PDF 업로드
    with st.expander("📄 PDF 문서 업로드 (선택)", expanded=False):
        uploaded_pdf = st.file_uploader("PDF 파일 업로드", type=["pdf"], key="pdf_uploader")
        if uploaded_pdf is not None:
            if st.session_state.get("pdf_filename") != uploaded_pdf.name:
                st.session_state["pdf_text"] = None
                st.session_state["pdf_filename"] = uploaded_pdf.name
            if st.session_state.get("pdf_text") is None:
                with st.spinner("PDF 텍스트 추출 중..."):
                    try:
                        st.session_state["pdf_text"] = extract_pdf_text(uploaded_pdf)
                    except Exception as e:
                        st.error(f"PDF 읽기 실패: {e}")
                        st.session_state["pdf_text"] = None
            if st.session_state.get("pdf_text"):
                char_count = len(st.session_state["pdf_text"])
                st.success(f"✅ {uploaded_pdf.name} ({char_count:,}자)")
                with st.expander("미리보기"):
                    st.text(st.session_state["pdf_text"][:1500] + "...")
                if st.button("🗑️ PDF 제거", key="remove_pdf"):
                    st.session_state["pdf_text"] = None
                    st.session_state["pdf_filename"] = None
                    st.rerun()
        else:
            if st.session_state.get("pdf_text"):
                st.session_state["pdf_text"] = None
                st.session_state["pdf_filename"] = None

    st.divider()

    # 예시 질문
    st.markdown("**💡 예시 질문**")
    examples = [
        "오늘 가장 많이 오른 종목은?",
        "삼성전자 최신 뉴스 요약해줘",
        "최근 공시에서 중요한 내용은?",
        "시가총액 가장 큰 종목은?",
        "뉴스 기반으로 어떤 이슈가 있어?",
        "PDF 내용을 요약해줘",
    ]
    ex_cols = st.columns(3)
    for i, ex in enumerate(examples):
        if ex_cols[i % 3].button(ex, key=f"ex_{i}", use_container_width=True):
            st.session_state["pending_question"] = ex

    st.divider()

    if "chat_messages" not in st.session_state:
        st.session_state["chat_messages"] = []

    for msg in st.session_state["chat_messages"]:
        with st.chat_message(msg["role"]):
            st.markdown(msg["content"])

    pending = st.session_state.pop("pending_question", None)
    user_input = st.chat_input("주식·뉴스·공시·PDF에 대해 무엇이든 물어보세요...") or pending

    if user_input:
        if not api_key_input:
            st.warning("사이드바에 OpenAI API 키를 입력해주세요.")
            st.stop()

        st.session_state["chat_messages"].append({"role": "user", "content": user_input})
        with st.chat_message("user"):
            st.markdown(user_input)

        with st.chat_message("assistant"):
            with st.spinner("답변 생성 중..."):
                try:
                    client = OpenAI(api_key=api_key_input)

                    # 뉴스 섹션
                    news_ctx = st.session_state.get("latest_news_context", "")
                    news_section = f"=== 뉴스 데이터 ===\n{news_ctx}" if news_ctx else ""

                    # 공시 섹션
                    dart_ctx = st.session_state.get("dart_context", "")
                    dart_section = f"=== 공시 데이터 ===\n{dart_ctx}" if dart_ctx else ""

                    # PDF 섹션
                    pdf_ctx = st.session_state.get("pdf_text", "")
                    pdf_fname = st.session_state.get("pdf_filename", "PDF")
                    pdf_section = f"=== PDF 문서: {pdf_fname} ===\n{pdf_ctx}" if pdf_ctx else ""

                    system_msg = SYSTEM_PROMPT.format(
                        stock_context=build_stock_context(quote_df),
                        news_section=news_section,
                        dart_section=dart_section,
                        pdf_section=pdf_section,
                    )

                    messages = [{"role": "system", "content": system_msg}] + st.session_state["chat_messages"][-20:]
                    stream = client.chat.completions.create(
                        model="gpt-4o-mini",
                        messages=messages,
                        stream=True,
                        temperature=0.3,
                    )
                    response_text = st.write_stream(
                        chunk.choices[0].delta.content or ""
                        for chunk in stream
                        if chunk.choices[0].delta.content
                    )
                except Exception as e:
                    err = str(e)
                    if "401" in err or "authentication" in err.lower():
                        response_text = "❌ OpenAI API 키가 올바르지 않습니다."
                    elif "429" in err or "rate limit" in err.lower():
                        response_text = "⚠️ API 요청 한도 초과. 잠시 후 다시 시도해주세요."
                    else:
                        response_text = f"⚠️ 오류: {err}"
                    st.error(response_text)

        st.session_state["chat_messages"].append({"role": "assistant", "content": response_text})

    if st.session_state.get("chat_messages"):
        if st.button("🗑️ 대화 초기화", type="secondary"):
            st.session_state["chat_messages"] = []
            st.rerun()

import os
import sys
import io
import datetime
from pathlib import Path
from dotenv import load_dotenv
from PIL import Image
from korean_lunar_calendar import KoreanLunarCalendar
from playwright.sync_api import sync_playwright
from slack_sdk import WebClient
from slack_sdk.errors import SlackApiError
from kurly import clusters


def get_annual_holidays(year: int) -> dict[str, str]:
    """
    매년 설 당일(음력 1월 1일)과 추석 당일(음력 8월 15일)의 양력 날짜를 자동 계산합니다.
    연도가 바뀌어도 코드를 수정할 필요가 없습니다.
    """
    cal = KoreanLunarCalendar()

    # 설 당일 (음력 1월 1일, 윤달 아님)
    cal.setLunarDate(year, 1, 1, False)
    seollal = cal.SolarIsoFormat()

    # 추석 당일 (음력 8월 15일, 윤달 아님)
    cal.setLunarDate(year, 8, 15, False)
    chuseok = cal.SolarIsoFormat()

    return {
        seollal: "설 당일",
        chuseok: "추석 당일",
    }


# 📆 오늘 날짜 확인 및 휴무일(설 당일, 추석 당일) 체크
today_date = datetime.date.today()
today_str = today_date.strftime("%Y-%m-%d")
ANNUAL_HOLIDAYS = get_annual_holidays(today_date.year)

if today_str in ANNUAL_HOLIDAYS:
    holiday_name = ANNUAL_HOLIDAYS[today_str]
    print(f"📢 오늘({today_str})은 {holiday_name} 휴무이므로 공지를 실행하지 않습니다.")
    sys.exit(0)

# 환경 변수에서 Slack 토큰 로드
load_dotenv()
SLACK_TOKEN = os.environ.get("SLACK_TOKEN")
if not SLACK_TOKEN:
    print("⚠️ SLACK_TOKEN 환경 변수가 설정되지 않았습니다.")
    sys.exit(1)

# 파일 경로 설정
BASE_DIR = Path(__file__).resolve().parent
HTML_PATH = BASE_DIR / "전기차 충전구역 이용 안내.html"
GIF_PATH = BASE_DIR / "ev_charging_guide_preview.gif"


def generate_autoplay_gif(
    html_path: Path,
    gif_path: Path,
    scene_hold_sec: float = 2.4,
    fps: int = 10,
) -> Path:
    """
    HTML의 5개 3D 모션그래픽 씬을 렌더링하여 슬랙 인라인 자동재생용 GIF로 생성합니다.
    - 상/하단 컨트롤 버튼을 숨기고 깔끔한 DID 전광판 화면만 캡처합니다.
    - 슬랙 인라인 자동재생 용량 제한을 넘지 않도록 최적 해상도(720x405) 및 팔레트 양자화를 적용합니다.
    """
    if gif_path.exists():
        print(f"✅ 기존 미리보기 GIF를 사용합니다: {gif_path.name}")
        return gif_path

    if not html_path.exists():
        raise FileNotFoundError(f"HTML 파일을 찾을 수 없습니다: {html_path}")

    print("🎬 HTML 3D 모션그래픽을 슬랙 자동재생용 GIF로 변환 중입니다...")
    frames = []
    frames_per_scene = int(scene_hold_sec * fps)
    frame_interval_ms = int(1000 / fps)

    with sync_playwright() as p:
        # Headless 환경에서도 Three.js WebGL이 정상 렌더링되도록 SwiftShader 활성화
        browser = p.chromium.launch(
            headless=True,
            args=["--use-gl=angle", "--use-angle=swiftshader", "--enable-webgl"],
        )
        page = browser.new_page(
            viewport={"width": 960, "height": 540},
            device_scale_factor=1,
        )
        page.goto(html_path.as_uri(), wait_until="networkidle")

        # 폰트 및 Three.js 초기 렌더링 대기
        page.wait_for_timeout(800)

        # 공지 미리보기용으로 상단 버튼(헤더)과 하단 컨트롤바(푸터) 숨김 처리 및 수동 씬 제어 전환
        page.evaluate("""
            () => {
                if (typeof isPlaying !== 'undefined') isPlaying = false;
                const header = document.querySelector('header');
                const footer = document.querySelector('footer');
                if (header) header.style.display = 'none';
                if (footer) footer.style.display = 'none';
            }
        """)

        # 5개 씬을 순서대로 순회하며 3D 팝인·부유 애니메이션 프레임 캡처
        for scene_idx in range(5):
            page.evaluate(f"goToScene({scene_idx})")
            # 텍스트 CSS 진입 애니메이션이 선명하게 자리잡을 때까지 잠깐 대기
            page.wait_for_timeout(250)

            for step in range(frames_per_scene):
                # 상단 진행 바도 자연스럽게 차오르도록 동기화
                pct = ((step + 1) / frames_per_scene) * 100
                page.evaluate(
                    f"document.getElementById('progressBar').style.width = '{pct}%'"
                )

                png_bytes = page.screenshot(type="png")
                img = Image.open(io.BytesIO(png_bytes)).convert("RGB")
                img = img.resize((720, 405), Image.Resampling.LANCZOS)
                frames.append(img.quantize(colors=128, method=Image.Quantize.MEDIANCUT))

                page.wait_for_timeout(frame_interval_ms)

        browser.close()

    # 무한 반복(loop=0) 애니메이션 GIF 저장
    frames[0].save(
        gif_path,
        save_all=True,
        append_images=frames[1:],
        duration=frame_interval_ms,
        loop=0,
        optimize=True,
    )
    size_mb = gif_path.stat().st_size / (1024 * 1024)
    print(f"✅ 자동재생 GIF 생성 완료: {gif_path.name} ({size_mb:.2f} MB)")
    return gif_path


def send_slack_notice(message: str, channel: str, gif_path: Path = None):
    """
    슬랙 채널에 공지 메시지와 자동 재생 미리보기(GIF)를 함께 전송합니다.
    """
    client = WebClient(token=SLACK_TOKEN)
    try:
        if gif_path and gif_path.exists():
            client.files_upload_v2(
                channel=channel,
                file=str(gif_path),
                filename="평택클러스터_8층_전기차충전구역_이용안내.gif",
                title="전기차 충전구역 이용 및 안전 수칙 (자동 재생 안내)",
                initial_comment=message,
            )
        else:
            client.chat_postMessage(channel=channel, text=message)
        print(f"📨 전송 완료: {channel}")
    except SlackApiError as e:
        error_detail = e.response.get("error", str(e)) if e.response else str(e)
        print(f"⚠️ Error sending message to {channel} : {error_detail}")


def build_notice_body() -> str:
    """
    컬리 인사총무 슬랙 공지 레이아웃(숫자 이모지 + 인용 블록 + 하단 담당자 멘션) 적용 본문
    """
    # 💡 제목 클릭 시 이동할 웹페이지(노션 또는 GitHub Pages) URL이 있다면 입력 (없으면 None)
    PAGE_URL = None  # 예: "https://kurly-facility.github.io/ev-guide/"

    # 💡 하단 문의사항에 파란색 멘션 태그로 띄울 담당자 Slack 멤버 ID 입력
    # 예: "<@U01ABCDEF> <@U02GHIJKL>" (멤버 프로필 우클릭 -> 멤버 ID 복사)
    MANAGER_MENTIONS = "총무·시설 파트 담당자"

    if PAGE_URL:
        header = f"*[공지 ｜ <{PAGE_URL}|8층 전기차 충전구역 이용 및 안전 수칙 안내>]*\n\n"
    else:
        header = "*[공지 ｜ 8층 전기차 충전구역 이용 및 안전 수칙 안내]*\n\n"

    notice_msg = (
        "1. *중요도* : 상\n"
        "2. *대상* : 평택 클러스터 임직원 전체\n"
        "3. *주요 내용*\n\n"
        "안녕하세요? 평택 클러스터 구성원 여러분!\n\n"
        " 8층 전기차 충전구역의 안전한 운영과 관련 법령 준수를 위해,\n"
        " 전기차 충전구역 이용 및 화재 예방 수칙을 안내드립니다.\n"
        " 이는 구성원 여러분의 안전과 쾌적한 주차 환경을 위한 중요한 사항이니 적극적인 협조 부탁드립니다.\n\n"
        ":one: *이용 대상 및 전용구역 안내*\n"
        "> - *위치* : 평택 클러스터 8층 전기차 충전구역 (녹색 구획 및 안내표지 구역)\n"
        "> - *가능 차종* : 전기자동차, 외부충전식 하이브리드(PHEV)\n"
        "> - *주차 불가* : 일반 내연기관차, 일반 하이브리드, 수소차\n\n"
        ":two: *필수 이용 에티켓 (충전 방해 금지)*\n"
        "> - *즉시 이동* : 다음 사용자를 위해 충전 완료 후 즉시 차량 이동\n"
        "> - *제한 시간* : 급속 *1시간* / 완속 전기차 *14시간* · PHEV *7시간* 초과 시 단속 대상\n"
        "> - *적치 금지* : 충전구역 및 진입로 내 박스·파렛트·개인 물품 적치 및 통행 방해 금지\n\n"
        ":three: *화재 예방 및 안전 수칙*\n"
        "> - *충전 관리* : 완충 후 장시간 방치 지양 및 평소 *80% 수준* 충전 권장\n"
        "> - *화기 엄금* : 구역 내 및 인근 *흡연·화기 반입 절대 금지* (스파크·가연성 가스 폭발 예방)\n"
        "> - *사전 점검* : 충전 전 케이블·커넥터 파손 및 물기 확인 (충전 중 세차·정비 금지)\n\n"
        ":four: *법령 위반 과태료 안내*\n"
        "> - *10만 원* : 일반 차량 주차 · 충전 방해 · 주차 제한 시간 초과\n"
        "> - *20만 원* : 충전구역 구획선/표시 및 충전시설 훼손 (지자체 부과 기준)\n\n"
        ":five: *고장 및 위반 제보*\n"
        "> 충전기 고장, 시설 훼손, 불법 주차 발견 시 *사진(차량번호·위치 포함)*을 촬영하여 담당자에게 공유해 주시길 바랍니다.\n\n"
        "*:slack: 문의사항 :*\n"
        f"인사총무_시설담당자 : {MANAGER_MENTIONS}"
    )

    return header + notice_msg


def main():
    # 1. 공지 본문 생성
    body = build_notice_body()

    # 2. HTML -> 슬랙 미리보기 자동 재생 GIF 생성 (1회 생성 후 모든 채널에 재사용)
    gif_file = None
    try:
        gif_file = generate_autoplay_gif(HTML_PATH, GIF_PATH)
    except Exception as e:
        print(f"⚠️ GIF 변환 실패 (텍스트 공지만 전송합니다): {e}")

    # 3. 각 클러스터 슬랙 채널에 전송
    for cluster in clusters:
        send_slack_notice(body, cluster.channel, gif_file)


if __name__ == "__main__":
    main()

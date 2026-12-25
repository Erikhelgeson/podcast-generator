"""Daily podcast entry point for the local LaunchAgent."""
import argparse
import fcntl
import json
import os
import re
import subprocess
import sys
import time
import urllib.request
from contextlib import contextmanager
from datetime import date, datetime, timedelta
from pathlib import Path

from bs4 import BeautifulSoup
from openai import OpenAI

if __package__:
    from .newsletters import EASTERN, collect, mark_read
    from .audio_turns import parse_turns
    from .episode import draft_episode, render_episode
    from .leaders import current_leader
    from .philosophy import daily_reading
    from .realtime_audio import clear_parts, render as render_audio
else:  # run.sh invokes this file directly.
    from newsletters import EASTERN, collect, mark_read
    from audio_turns import parse_turns
    from episode import draft_episode, render_episode
    from leaders import current_leader
    from philosophy import daily_reading
    from realtime_audio import clear_parts, render as render_audio


def fetch_sports_news():
    print("Fetching daily sports headlines...")
    try:
        url = "https://sports.yahoo.com/rss/"
        req = urllib.request.Request(url, headers={'User-Agent': 'Mozilla/5.0'})
        with urllib.request.urlopen(req, timeout=8) as response:
            xml_data = response.read()
        soup = BeautifulSoup(xml_data, "xml")
        items = soup.find_all("item")
        
        sports_bulletin = []
        for item in items[:6]:
            title = item.title.text if item.title else ""
            desc = item.description.text if item.description else ""
            clean_desc = BeautifulSoup(desc, "html.parser").get_text()
            if title.strip():
                sports_bulletin.append(f"{title}: {clean_desc}")
            
        return sports_bulletin
    except Exception as e:
        print(f"Sports feed unavailable ({e}). Skipping sports.")
        return []

# ----------------------------------------------------
# 2. COUNTRY OF THE DAY SELECTOR
# ----------------------------------------------------
COUNTRIES_POOL = [
    {"name": "Germany", "wikidata": "Q183", "office": "Chancellor", "history": "Transitioning away from cheap Russian gas, struggling with high energy costs, and restructuring its manufacturing sectors.", "strengths": "Highly skilled workforce, premium engineering exports, and low public debt.", "weaknesses": "Extreme energy dependency, rapidly aging workforce, and slow digital infrastructure adoption."},
    {"name": "Taiwan", "wikidata": "Q865", "office": "President", "history": "Solidified its position as the undisputed capital of global advanced microchip manufacturing (TSMC) while navigating diplomatic pressure from China.", "strengths": "Near-monopoly on high-end computer chips, highly educated workforce, and robust trade network.", "weaknesses": "Geopolitical vulnerability, 97%+ dependency on imported energy, and exceptionally low birth rates."},
    {"name": "India", "wikidata": "Q668", "office": "Prime Minister", "history": "Underwent massive digital infrastructure rollouts, rapid economic growth, and positioned itself as a major manufacturing alternative.", "strengths": "Enormous young workforce, dominant IT and software export sector, and rapidly growing middle class.", "weaknesses": "Rigid bureaucratic regulations, high youth unemployment, and infrastructure gaps in rural areas."},
    {"name": "Japan", "wikidata": "Q17", "office": "Prime Minister", "history": "Recently began climbing out of a 30-year battle with economic deflation. Faced a historically weak Yen which boosted exports but made imported fuel expensive.", "strengths": "Global leader in high-tech manufacturing, immense foreign investments, and high social and economic stability.", "weaknesses": "The highest debt-to-GDP ratio in the developed world and severe population shrinkage."},
    {"name": "Mexico", "wikidata": "Q96", "office": "President", "history": "Benefited from a massive 'nearshoring' boom as US companies moved manufacturing hubs out of China to Mexico under the USMCA trade agreement.", "strengths": "Direct land borders and free trade with the US, highly competitive factory sector, and a large young labor pool.", "weaknesses": "Internal security challenges, underfunded energy grids, and water scarcity."},
    {"name": "Brazil", "wikidata": "Q155", "office": "President", "history": "Navigated major political swings while transforming into a global agricultural powerhouse, leading the world in soybean, beef, and coffee exports.", "strengths": "Incredible natural resources, a grid powered by over 80% renewable energy, and agricultural dominance.", "weaknesses": "Extremely complex tax systems, high government fiscal deficits, and transport/logistics bottlenecks."},
    {"name": "United Kingdom", "wikidata": "Q145", "office": "Prime Minister", "history": "Spanned a decade adjusting to the post-Brexit trade realities with Europe, enduring political shifts, low productivity, and high cost of living shocks.", "strengths": "Global financial powerhouse (London), elite university research, and a world-class services economy.", "weaknesses": "Slow productivity growth, trade frictions with neighboring EU markets, and high national debt."},
    {"name": "China", "wikidata": "Q148", "office": "President", "history": "Transitioned from double-digit explosive growth to slower, high-tech manufacturing. Experienced a severe property and real-estate debt crisis and worsening trade wars.", "strengths": "Unmatched global manufacturing supply chains, absolute dominance in green tech (EVs, batteries, solar).", "weaknesses": "Massive property sector debt, a shrinking demographic workforce, and heavy local government debt."},
    {"name": "Canada", "wikidata": "Q16", "office": "Prime Minister", "history": "Experienced a massive housing price boom and subsequent housing affordability crisis, while using high immigration to drive population growth.", "strengths": "Abundant critical minerals, oil, timber, and fresh water; highly educated workforce.", "weaknesses": "Low corporate productivity investment, housing bubble vulnerabilities, and high household debt."},
    {"name": "South Korea", "wikidata": "Q884", "office": "President", "history": "Saw explosive global growth of K-culture while its tech conglomerates (Samsung, SK Hynix) battled for global semiconductor supremacy.", "strengths": "Massive corporate spending on Research & Development, global tech dominance, and disciplined labor force.", "weaknesses": "The lowest birth rate in the world and extreme economic exposure to global computer chip market cycles."},
    {"name": "Australia", "wikidata": "Q408", "office": "Prime Minister", "history": "Successfully avoided major economic recessions for decades on the back of an unprecedented raw materials export boom.", "strengths": "Immense mineral and energy wealth, stable banking sector, and robust national sovereign wealth.", "weaknesses": "Economic vulnerability to climate events, housing affordability stress, and heavy export concentration on China."},
    {"name": "Saudi Arabia", "wikidata": "Q851", "office": "Prime Minister", "history": "Launched the massive 'Vision 2030' plan to transition the kingdom's economy away from oil dependency, deploying trillions via its Sovereign Wealth Fund.", "strengths": "The world's lowest oil extraction costs, vast cash reserves, and highly strategic trade geography.", "weaknesses": "Still heavily dependent on oil revenues to balance budgets and high public-sector salary costs."},
    {"name": "South Africa", "wikidata": "Q258", "office": "President", "history": "Struggled with severe, rolling electrical grid blackouts (loadshedding) that stunted growth, leading to historic coalition politics.", "strengths": "Deep reserves of critical minerals (platinum, gold, chromium) and the most advanced financial system in Africa.", "weaknesses": "Infrastructure bottlenecks (railway and power grids) and high youth unemployment (over 30%)."},
    {"name": "Turkey", "wikidata": "Q43", "office": "President", "history": "Endured years of runaway inflation due to unconventional interest rate policies, followed by a sudden pivot back to traditional economic principles.", "strengths": "Highly strategic location bridging Europe and Asia, dynamic private manufacturing sector, and young population.", "weaknesses": "Unstable currency (Lira), high foreign debt, and elevated inflation."},
    {"name": "Indonesia", "wikidata": "Q252", "office": "President", "history": "Instituted a famous 'downstreaming' policy—banning raw metal exports to force foreign companies to build factories locally.", "strengths": "The world's largest nickel reserves and a massive, young, tech-savvy population.", "weaknesses": "Infrastructural challenges across 17,000 islands and high vulnerability to natural disasters."},
    {"name": "Switzerland", "wikidata": "Q39", "office": "Federal Council", "history": "Maintained rock-solid inflation and growth, but experienced a massive shakeup when Credit Suisse collapsed and was absorbed by UBS.", "strengths": "The Swiss Franc safe-haven status, global hub for pharmaceutical and financial giants, and top-tier innovation.", "weaknesses": "Severe banking concentration (UBS is now larger than the entire Swiss annual GDP)."},
    {"name": "France", "wikidata": "Q142", "office": "President", "history": "Faced domestic labor protests over retirement reforms while launching a major nuclear power renaissance and green tech manufacturing drive.", "strengths": "A highly stable, low-carbon electricity grid powered 70%+ by nuclear energy, and unmatched luxury export giants (LVMH).", "weaknesses": "Very high public debt levels and rigid labor regulations."},
    {"name": "Italy", "wikidata": "Q38", "office": "Prime Minister", "history": "Navigated chronic slow GDP growth while receiving the largest share of the European Union's post-pandemic recovery fund.", "strengths": "World-famous industrial manufacturing cluster (machinery, fashion, food) and high family savings rates.", "weaknesses": "One of the oldest populations in the world and high sovereign debt (around 140% of GDP)."},
    {"name": "Russia", "wikidata": "Q159", "office": "President", "history": "Shifted into a highly state-directed 'war economy' following severe Western sanctions, diverting its entire commodity trade toward India and China.", "strengths": "Vast reserves of oil, gas, metals, and wheat; self-sufficient defense industry.", "weaknesses": "Deep international isolation, labor shortages, and complete long-term reliance on China for technology imports."},
    {"name": "United States", "wikidata": "Q30", "office": "President", "history": "Pioneered the tech and AI boom while implementing massive subsidies to bring semiconductor and green factories back home.", "strengths": "The world's reserve currency (US Dollar), global tech and financial dominance, and complete energy self-sufficiency.", "weaknesses": "Deep political polarization and an enormous, expanding national debt."}
]

def get_country_of_the_day(day):
    day_of_year = day.timetuple().tm_yday
    index = day_of_year % len(COUNTRIES_POOL)
    return COUNTRIES_POOL[index]


ROOT = Path(__file__).resolve().parents[1]
STATE = ROOT / ".podcast"
LIBRARY = Path.home() / "Documents" / "Personal" / "Daily podcasts"
KEEP_EPISODES = 3
RETRIES = ((6, 15), (6, 45), (7, 15), (7, 45), (8, 0))


def save(path, contents):
    tmp = path.with_suffix(".tmp")
    tmp.write_text(contents, encoding="utf-8")
    tmp.replace(path)


def save_state(state):
    save(STATE / "history.json", json.dumps(state, indent=2))


def files(day, folder=None):
    # Keep drafts and audio in progress private until the MP3 passes validation.
    if folder is None:
        folder = STATE
    stamp = day.strftime("%Y_%m_%d")
    return folder / f"podcast_script_{stamp}.txt", folder / f"podcast_{stamp}.mp3"


def playable(path):
    if not path.is_file() or path.stat().st_size < 16000:
        return False
    if sys.platform.startswith("linux"):
        result = subprocess.run(
            ["ffprobe", "-v", "error", "-select_streams", "a:0", "-show_entries",
             "stream=codec_name,duration", "-of", "json", str(path)],
            capture_output=True, text=True, timeout=15)
        if result.returncode:
            return False
        streams = json.loads(result.stdout).get("streams", [])
        return bool(streams and streams[0].get("codec_name") == "mp3"
                    and float(streams[0].get("duration", 0)) >= 1)
    result = subprocess.run(["/usr/bin/afinfo", str(path)], capture_output=True, text=True, timeout=15)
    duration = re.search(r"estimated duration:\s*([\d.]+)", result.stdout)
    return (result.returncode == 0 and "MPG3" in result.stdout and duration is not None
            and float(duration[1]) >= 1)


def prepare(day, transition, state, *, before_draft=None):
    start = date.fromisoformat(state["start"])
    stop = day + timedelta(days=1) if transition else day
    articles, flags, partial = collect(start, stop, set(state["processed"]))
    if transition and (len(articles) != 3 or partial):
        raise RuntimeError("Expected exactly three transition newsletters")
    if partial and now().hour < 8:
        raise RuntimeError("Retry incomplete inbox before the final checkpoint")
    if partial:
        print("Partial inbox recovery. Retaining the date window for the next run.")
    sports = fetch_sports_news()
    country = get_country_of_the_day(day)
    reading = daily_reading(day)
    print(f"Drafting {day} with {len(articles)} newsletters and a spotlight on {country['name']}")
    if before_draft:
        before_draft(day)
    episode = draft_episode(OpenAI(timeout=100), list(articles.values()), sports, country, reading)
    leader = current_leader(country, day)
    yesterday = day - timedelta(days=1)
    if transition:
        period = day.strftime("%A, %B %-d")
    elif start == yesterday:
        period = yesterday.strftime("yesterday, %A, %B %-d")
    else:
        period = f"{start:%B %-d} through {yesterday:%B %-d}"
    script = render_episode(episode, len(articles), reading, len(sports), country["name"], leader,
                            period=period)
    if transition and "[Story]" not in script:
        raise RuntimeError("Transition draft missing news")
    save(files(day)[0], script)
    state["draft"] = {"day": day.isoformat(), "ids": list(articles), "flags": flags,
                      "next": (start if partial or transition else day).isoformat()}
    save_state(state)


def finish(state):
    draft = state.pop("draft")
    state["start"] = draft["next"]
    state["processed"].extend(draft["ids"])
    state["completed"] = draft["day"]
    state.setdefault("episodes", []).append(draft["day"])
    if draft["flags"]["uids"]:
        state["pending"].append(draft["flags"])
    save_state(state)


def acknowledge(state):
    # A stale mailbox identity must not block later batches.
    failure = None
    for batch in list(state["pending"]):
        try:
            mark_read(batch)
        except Exception as exc:
            failure = exc
        else:
            state["pending"].remove(batch)
            save_state(state)
    if failure:
        raise failure


def run(day, transition=False):
    history = STATE / "history.json"
    if not history.exists():
        start = day if transition else day - timedelta(days=1)
        save_state({"start": start.isoformat(), "processed": [], "pending": []})
    state = json.loads(history.read_text())
    # Recover a crash between the atomic MP3 rename and committing the ledger.
    draft = state.get("draft")
    if draft and playable(files(date.fromisoformat(draft["day"]))[1]):
        finish(state)
    script, audio = files(day)
    if (state.get("completed") == day.isoformat() and not audio.exists()
            and playable(files(day, LIBRARY)[1])):
        print(f"Verified published {day} MP3. Skipping generation.")
    elif playable(audio):
        print(f"Verified existing {day} MP3. Skipping generation.")
    else:
        restoring = state.get("completed") == day.isoformat()
        if restoring and not script.exists():
            script = files(day, LIBRARY)[0]
            if not script.is_file() or script.is_symlink():
                raise RuntimeError("Completed episode and script both missing")
        if not restoring and (state.get("draft", {}).get("day") != day.isoformat() or not script.exists()):
            prepare(day, transition, state)
        print(f"Rendering {audio.name}")
        cost = render_audio(parse_turns(script.read_text()), audio, recover=True)
        if not playable(audio):
            raise RuntimeError("MP3 failed validation")
        print(f"Validated {audio.name}. Estimated audio cost USD {cost:.4f}")
        if not restoring:
            finish(state)
    publish(state)
    try:
        clear_parts(audio)
    except OSError:
        print("Could not remove local audio checkpoints.")
    acknowledge(state)


def now():
    return datetime.now(EASTERN)


def log(message):
    print(f"{now():%Y-%m-%d %H:%M:%S %Z} {message}", flush=True)


def notify():
    try:
        subprocess.run(["/usr/bin/osascript", "-e",
                        'display notification "Check podcast.log for the failed step." '
                        'with title "Daily podcast needs attention"'], check=True, timeout=10)
    except (OSError, subprocess.SubprocessError):
        log("Could not deliver macOS notification.")


def publish(state):
    # launchd can access known files even when macOS denies directory listings.
    # The ledger also remembers unfinished deliveries across retries and outages.
    days = sorted({date.fromisoformat(d) for d in state.get("episodes", [])})
    for day in reversed(days[-KEEP_EPISODES:]):
        for source, target in zip(files(day), files(day, LIBRARY)):
            if source.is_symlink() or target.is_symlink():
                raise RuntimeError("Unexpected link in episode path")
            if source.exists():
                if target.exists():
                    raise FileExistsError(target)
                source.rename(target)
            if not target.is_file() or not target.stat().st_size:
                raise RuntimeError("Missing published episode file")

    # Retire older pairs only after all retained pairs are in place. If interrupted,
    # the ledger still contains the old dates and the next run resumes cleanup.
    for day in days[:-KEEP_EPISODES]:
        for path in (*files(day, LIBRARY), *files(day)):
            if not path.is_symlink():
                path.unlink(missing_ok=True)
    if len(days) > KEEP_EPISODES:
        state["episodes"] = [d.isoformat() for d in days[-KEEP_EPISODES:]]
        save_state(state)
        log(f"Retired {len(days) - KEEP_EPISODES} older episode(s)")


@contextmanager
def keep_awake():
    with subprocess.Popen(["/usr/bin/caffeinate", "-i", "-w", str(os.getpid())]) as guard:
        try:
            yield
        finally:
            guard.terminate()


def wait_for_retry(day, target):
    # A single long sleep can continue counting down after macOS wakes.
    # Recheck wall time and retry early when the computer was suspended.
    previous = now()
    while previous.date() == day and previous < target:
        time.sleep(min(15, (target - previous).total_seconds()))
        current = now()
        if (current - previous).total_seconds() > 45:
            return current.date() == day
        previous = current
    return previous.date() == day


def scheduled(day, transition=False, *, task=None):
    task = task or run
    alerted = False
    while True:
        try:
            log(f"Starting episode for {day}")
            with keep_awake():
                task(day, transition)
            log(f"Episode for {day} complete")
            return 0
        except Exception as exc:
            # SDK errors can contain private request details. Log location and type only.
            frame = exc.__traceback__
            while frame.tb_next and Path(frame.tb_next.tb_frame.f_code.co_filename).parent == ROOT / "src":
                frame = frame.tb_next
            log(f"Failed at {frame.tb_frame.f_code.co_name}:{frame.tb_lineno} ({type(exc).__name__})")
        current = now()
        if current.date() != day:
            return 1
        for hour, minute in RETRIES:
            target = datetime(day.year, day.month, day.day, hour, minute, tzinfo=EASTERN)
            if target > current:
                break
        else:
            if not alerted:
                notify()
                alerted = True
            target = current + timedelta(minutes=30)
        log(f"Retry scheduled for {target:%H:%M %Z} or on wake today")
        if not wait_for_retry(day, target):
            return 1


def main():
    parser = argparse.ArgumentParser()
    parser.add_argument("--transition", action="store_true",
                        help="Use today's three newsletters for the December 20, 2026 handoff")
    args = parser.parse_args()
    day = now().date()
    if args.transition and day != date(2026, 12, 20):
        parser.error("Transition is restricted to December 20, 2026")
    os.umask(0o077)
    STATE.mkdir(exist_ok=True)
    with (STATE / "lock").open("a") as lock:
        try:
            fcntl.flock(lock, fcntl.LOCK_EX | fcntl.LOCK_NB)
        except BlockingIOError:
            log("Another podcast run is active.")
            return 0
        result = scheduled(day, args.transition)
        # If the Mac slept through the next launch time while this process
        # held the lock, launchd may have coalesced the two scheduled starts.
        current = now()
        if current.date() > day and (current.hour, current.minute) >= (5, 55):
            return scheduled(current.date())
        return result


if __name__ == "__main__":
    raise SystemExit(main())

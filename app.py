import asyncio
from datetime import datetime, timedelta
from playwright.async_api import async_playwright, TimeoutError as PWTimeout
from playwright_stealth.stealth import Stealth
import requests

# --------------------------------------------------
# Telegram credentials
# --------------------------------------------------
BOT_TOKENS = [
    "8596349324:AAHWqKO9zVuje7i8u-XKJq82ELbi7Hi3dgc",
    "8864548139:AAH3tCSzfOQLmSzBGzzFdsEMJ5FY3DBsZj0",
]
CHAT_ID = "-5042151496"

HEADFUL = True
MAX_RETRIES = 3
RETRY_DELAY = 4

RUN_TIMES = [
    "04:15", "04:30", "06:00",
    "07:50", "08:10", "08:20", "08:30",
    "11:05", "11:20", "12:20",
    "14:00", "14:55", "15:12",
    "17:45", "18:15", "18:35",
    "22:40", "23:16"
]

# --------------------------------------------------
# Helpers
# --------------------------------------------------
def send_telegram(msg: str):
    for bot_token in BOT_TOKENS:
        try:
            requests.post(
                f"https://api.telegram.org/bot{bot_token}/sendMessage",
                json={"chat_id": CHAT_ID, "text": msg},
                timeout=10
            )
        except Exception as e:
            print("Telegram error:", e)


async def human_type(page, selector, text, delay=0.12):
    await page.focus(selector)
    for char in text:
        await page.keyboard.type(char, delay=delay)
    await asyncio.sleep(0.3)


def build_url(date_obj):
    date_str = date_obj.strftime("%Y-%m-%d")
    return (
        "https://www.finnair.com/fi-en/booking/flight-selection?"
        f"json=%7B%22flights%22:%5B%7B%22origin%22:%22HEL%22,"
        f"%22destination%22:%22OUL%22,%22departureDate%22:%22{date_str}%22%7D%5D,"
        "%22cabin%22:%22MIXED%22,%22adults%22:1,%22c15s%22:0,"
        "%22children%22:0,%22infants%22:0%7D"
    )


def parse_dep_time(time_str: str) -> int:
    try:
        hhmm = time_str.strip().split()[0]
        h, m = hhmm.split(":")
        return int(h) * 60 + int(m)
    except:
        return 9999


# --------------------------------------------------
# SAFE CLICK — waits for element to be enabled
# --------------------------------------------------
async def click_when_enabled(page, selector, timeout=30000):
    locator = page.locator(selector)
    await locator.wait_for(state="visible", timeout=timeout)
    elapsed = 0
    while await locator.is_disabled():
        await asyncio.sleep(0.3)
        elapsed += 300
        if elapsed > timeout:
            raise Exception(f"Timeout waiting for enabled: {selector}")
    await locator.click()


# --------------------------------------------------
# SAFE WAIT
# --------------------------------------------------
async def safe_wait(page, selector, timeout=20000, label="element"):
    try:
        await page.wait_for_selector(selector, timeout=timeout)
    except PWTimeout:
        raise PWTimeout(f"Could not find '{label}' ({selector}) within {timeout}ms")


# --------------------------------------------------
# DISMISS COOKIE BANNER
# --------------------------------------------------
async def dismiss_cookies(page):
    try:
        await page.wait_for_selector('[data-testid="cookie-consent-modal"]', timeout=8000)
        await page.locator('[data-testid="cookie-allow-all-btn"] button').click()
        await asyncio.sleep(1)
    except:
        pass


# --------------------------------------------------
# FIND EARLIEST FLIGHT INDEX
# --------------------------------------------------
async def find_earliest_index(flight_cards) -> int:
    count = await flight_cards.count()
    if count == 1:
        return 0
    earliest_index = 0
    earliest_minutes = 9999
    for i in range(count):
        card = flight_cards.nth(i)
        try:
            dep_span = card.locator("fcom-timeline span.medium-type").first
            dep_text = await dep_span.inner_text()
            minutes = parse_dep_time(dep_text)
            print(f"  → Flight {i}: departure '{dep_text.strip()}' = {minutes} min")
            if minutes < earliest_minutes:
                earliest_minutes = minutes
                earliest_index = i
        except Exception as e:
            print(f"  → Could not read time for flight {i}: {e}")
    print(f"  → Earliest is flight {earliest_index} ({earliest_minutes} min)")
    return earliest_index


# --------------------------------------------------
# SELECT FARE INSIDE A SPECIFIC CARD
# Priority: Classic → Flex → Superlight
# --------------------------------------------------
async def select_fare_in_card(card):
    economy_btn = card.locator('[data-testid="fare-family-list-button-ECONOMY"]')
    await economy_btn.wait_for(state="visible", timeout=10000)

    # Click until drawer is open
    for attempt in range(4):
        btn_class = await economy_btn.get_attribute("class") or ""
        if "expander-open" in btn_class:
            print("  → Economy drawer open ✓")
            break
        print(f"  → Opening Economy drawer (attempt {attempt + 1})...")
        await economy_btn.click()
        await asyncio.sleep(1)
    else:
        raise Exception("Economy drawer did not open after 4 attempts")

    await asyncio.sleep(1)

    classic    = card.locator('[data-testid="fare-family-list-option-economy-classic"]')
    flex       = card.locator('[data-testid="fare-family-list-option-economy-flex"]')
    superlight = card.locator('[data-testid="fare-family-list-option-economy-superlight"]')

    classic_count    = await classic.count()
    flex_count       = await flex.count()
    superlight_count = await superlight.count()

    print(f"  → Fares — Classic: {classic_count}, Flex: {flex_count}, Superlight: {superlight_count}")

    async def pick(locator, name, testid_prefix):
        await locator.first.click()
        await asyncio.sleep(0.5)
        if await locator.first.locator('[data-testid="fare-family-card-true"]').count() == 0:
            await locator.first.locator(f'[data-testid^="{testid_prefix}"]').click()
            await asyncio.sleep(0.5)
        print(f"  → Selected {name} ✓")
        return name

    if classic_count > 0:
        return await pick(classic, "Economy Classic", "fare-family-label-ECLASIC")
    elif flex_count > 0:
        return await pick(flex, "Economy Flex", "fare-family-label-EFLEX")
    elif superlight_count > 0:
        return await pick(superlight, "Economy Superlight", "fare-family-label-ESLIGHT")
    else:
        raise Exception("No fare options found inside Economy drawer (Classic, Flex, Superlight)")


# --------------------------------------------------
# SELECT EARLIEST FLIGHT + OPEN ITS ECONOMY DRAWER
# --------------------------------------------------
async def select_flight_and_fare(page):
    await safe_wait(page, 'fin-air-bounds-bound-selection', timeout=30000, label="flight list")

    flight_cards = page.locator('fin-air-bounds-bound-selection')
    count = await flight_cards.count()
    print(f"  → Found {count} flights in list")

    if count == 0:
        raise Exception("No flights found in the list")

    # Try sort button
    sort_used = False
    try:
        sort_btn = page.locator("#sort-flights-button")
        await sort_btn.wait_for(state="visible", timeout=6000)
        if not await sort_btn.is_disabled():
            await sort_btn.click(force=True)
            await asyncio.sleep(0.5)
            opt = page.locator("#sort-flights-option-3")
            await opt.wait_for(state="visible", timeout=5000)
            await opt.click()
            await asyncio.sleep(1.5)
            sort_used = True
            print("  → Sorted using sort button")
    except:
        pass

    if sort_used or count == 1:
        target_index = 0
    else:
        print("  → Finding earliest flight manually...")
        target_index = await find_earliest_index(flight_cards)

    # Re-fetch after potential sort re-render
    flight_cards = page.locator('fin-air-bounds-bound-selection')
    target_card = flight_cards.nth(target_index)

    # Read metadata BEFORE clicking anything
    try:
        operator      = await target_card.locator("div.bound-details div.nordic-blue-900-text.overflow-hidden").first.inner_text()
        flight_number = await target_card.locator('[data-testid="flight-numbers"]').first.inner_text()
        dep_time      = await target_card.locator("fcom-timeline span.medium-type").nth(0).inner_text()
        dep_airport   = await target_card.locator("fcom-timeline span.airport").nth(0).inner_text()
        arr_time      = await target_card.locator("fcom-timeline span.medium-type").nth(1).inner_text()
        arr_airport   = await target_card.locator("fcom-timeline span.airport").nth(1).inner_text()
    except:
        operator = flight_number = dep_time = dep_airport = arr_time = arr_airport = "Unknown"

    print(f"  → Target flight: {flight_number.strip()} dep {dep_time.strip()}")

    # Click Economy drawer inside this specific card — selects it AND opens fare options
    fare_chosen = await select_fare_in_card(target_card)

    return {
        "operator":      operator.strip(),
        "flight_number": flight_number.strip(),
        "dep_time":      dep_time.strip(),
        "dep_airport":   dep_airport.strip(),
        "arr_time":      arr_time.strip(),
        "arr_airport":   arr_airport.strip(),
        "fare":          fare_chosen,
    }


# --------------------------------------------------
# ONE SCRAPE ATTEMPT for a single date
# --------------------------------------------------
async def scrape_date(page, flight_date, url):
    print(f"  → Loading {flight_date.strftime('%Y-%m-%d')}")
    await page.goto(url, timeout=60000)
    await asyncio.sleep(2)

    await dismiss_cookies(page)

    # Detect NO flights page
    try:
        await page.wait_for_selector('[data-testid="title"]', timeout=5000)
        title_text = await page.locator('[data-testid="title"]').inner_text()
        if "no flights" in title_text.lower():
            return None
    except:
        pass

    meta = await select_flight_and_fare(page)

    # Continue to passenger page
    await click_when_enabled(page, '[data-testid="cta-main-button"] button')

    # Fill passenger details
    await safe_wait(page, '[data-testid="passenger-0"]', timeout=20000, label="passenger form")
    await page.locator('[data-testid="mr"]').click()
    await human_type(page, "#firstName-0", "John")
    await human_type(page, "#lastName-0", "Doe")
    await human_type(page, "#email-0", "email@email.com")
    await page.locator("#tel-country-code-0").select_option("FI|358")
    await human_type(page, "#tel-national-0", "400000000")

    # Continue to seat map
    await click_when_enabled(page, '[data-testid="cta-main-button"] button')

    # Wait for seat map
    await safe_wait(page, ".seat", timeout=30000, label="seat map")
    await asyncio.sleep(5)

    total    = await page.locator(".seat").count()
    occupied = await page.locator(".seat-occupied").count()

    if total == 0:
        raise Exception("Seat map rendered but 0 seats found — incomplete render, retrying")

    return {
        "date":          flight_date.strftime("%Y-%m-%d"),
        "operator":      meta["operator"],
        "flight_number": meta["flight_number"],
        "dep_time":      meta["dep_time"],
        "dep_airport":   meta["dep_airport"],
        "arr_time":      meta["arr_time"],
        "arr_airport":   meta["arr_airport"],
        "fare":          meta["fare"],
        "total":         total,
        "occupied":      occupied,
    }


# --------------------------------------------------
# Flight Checker — fresh browser on every failed attempt
# --------------------------------------------------
async def check_flight():
    for day_offset in [0, 1]:
        flight_date = datetime.today() + timedelta(days=day_offset)
        url         = build_url(flight_date)

        print(f"\nChecking: {flight_date.strftime('%Y-%m-%d')} HEL → OUL")

        last_error = None
        result     = None

        for attempt in range(1, MAX_RETRIES + 1):
            # Fresh browser on every attempt
            async with async_playwright() as p:
                browser = await p.chromium.launch(headless=not HEADFUL)
                context = await browser.new_context(viewport={"width": 1600, "height": 900})
                page    = await context.new_page()

                stealth = Stealth()
                await stealth.apply_stealth_async(page)

                try:
                    print(f"  Attempt {attempt}/{MAX_RETRIES}...")
                    result = await scrape_date(page, flight_date, url)
                    print(f"  ✅ Success on attempt {attempt}")
                    await browser.close()
                    break

                except Exception as e:
                    last_error = e
                    print(f"  ⚠️  Attempt {attempt} failed: {e}")
                    await browser.close()
                    print(f"  🔴 Browser closed.")
                    if attempt < MAX_RETRIES:
                        print(f"  ↻  Opening fresh browser in {RETRY_DELAY}s...")
                        await asyncio.sleep(RETRY_DELAY)
                    else:
                        print(f"  ✗  All {MAX_RETRIES} attempts exhausted.")

        if result is None and last_error is None:
            print(f"  No flights on {flight_date.strftime('%Y-%m-%d')}, trying tomorrow...")
            continue

        if result is None:
            send_telegram(
                f"⚠️ Flight check FAILED ({flight_date.strftime('%Y-%m-%d')} HEL → OUL)\n"
                f"Tried {MAX_RETRIES} times with fresh browser each time.\n"
                f"Last error: {last_error}"
            )
            return

        send_telegram(
            f"✈️ Flight Report ({result['date']} HEL → OUL)\n\n"
            f"Operator: {result['operator']}\n"
            f"Flight:   {result['flight_number']}\n"
            f"Fare:     {result['fare']}\n\n"
            f"Departure: {result['dep_time']} {result['dep_airport']}\n"
            f"Arrival:   {result['arr_time']} {result['arr_airport']}\n\n"
            f"🪑 Total seats:  {result['total']}\n"
            f"🔴 Occupied:     {result['occupied']}\n"
            f"🟢 Available:    {result['total'] - result['occupied']}"
        )
        return

    send_telegram("No flights available today or tomorrow (HEL → OUL).")


# --------------------------------------------------
# Scheduler
# --------------------------------------------------
is_running = False

async def scheduler():
    global is_running

    await check_flight()

    while True:
        now = datetime.now().strftime("%H:%M")
        if now in RUN_TIMES and not is_running:
            is_running = True
            try:
                await check_flight()
            finally:
                is_running = False
            await asyncio.sleep(60)
        await asyncio.sleep(1)


# --------------------------------------------------
# Entry point
# --------------------------------------------------
if __name__ == "__main__":
    asyncio.run(scheduler())
"""Exercise the complete photo review flow using browser form submissions."""

from __future__ import annotations

import re
from datetime import UTC, datetime
from typing import TYPE_CHECKING
from urllib.parse import urlsplit

import pytest

if TYPE_CHECKING:
    from playwright.sync_api import ConsoleMessage, Error, Page, Response


def _grid_order(page: Page) -> list[str]:
    values: list[str] = page.locator(".review-grid input[name=selected_id]").evaluate_all(
        "(inputs) => inputs.map(input => input.value)"
    )
    return values


@pytest.mark.e2e
def test_photo_review_flow(chromium_page: Page, gallery_url: str) -> None:
    expect = pytest.importorskip("playwright.sync_api").expect
    page = chromium_page
    console_errors: list[str] = []
    page_errors: list[str] = []
    csp_violations: list[str] = []
    failed_responses: list[str] = []

    def on_console(message: ConsoleMessage) -> None:
        text = message.text
        if message.type == "error":
            console_errors.append(text)
        if any(
            marker in text.lower()
            for marker in (
                "securitypolicyviolation",
                "content security policy",
                "refused to",
            )
        ):
            csp_violations.append(text)

    def on_page_error(error: Error) -> None:
        page_errors.append(str(error))

    def on_response(response: Response) -> None:
        if response.status >= 400:
            path = urlsplit(response.url).path
            failed_responses.append(f"{response.request.method} {path} {response.status}")

    page.on("response", on_response)
    page.on("console", on_console)
    page.on("pageerror", on_page_error)
    page.add_init_script(
        """document.addEventListener("securitypolicyviolation", event => {
            console.error("securitypolicyviolation", event.violatedDirective);
        });"""
    )

    page.goto(f"{gallery_url}/login")
    page.get_by_label("Username").fill("admin")
    page.get_by_label("Password", exact=True).fill("admin")
    page.get_by_role("button", name="Sign in").click()
    expect(page).to_have_url(f"{gallery_url}/account/password")
    expect(page.get_by_role("heading", name="Change your password")).to_be_visible()
    page.get_by_label("Current password").fill("admin")
    page.get_by_label("New password", exact=True).fill("synthetic browser passphrase")
    page.get_by_label("Confirm new password").fill("synthetic browser passphrase")
    page.get_by_role("button", name="Save account").click()
    expect(page).to_have_url(f"{gallery_url}/")

    page.get_by_role("link", name="Select people").click()
    person_a = page.get_by_role("checkbox", name=re.compile("Person A"))
    person_c = page.get_by_role("checkbox", name=re.compile(re.escape("Person <C>")))
    expect(page.get_by_text("Person <C>", exact=True)).to_be_visible()
    person_a.check()
    person_c.check()
    page.get_by_role("button", name="Save selection").click()
    page.reload()
    expect(person_a).to_be_checked()
    expect(person_c).to_be_checked()

    page.get_by_role("link", name="Home").click()
    page.get_by_role("link", name="Search photos").click()
    month = page.get_by_label("Month", exact=True)
    # The production default follows the clock. Select December for a fixture
    # that runs in any calendar month, without changing the server clock.
    expect(month).to_have_value(str(datetime.now(UTC).month))
    month.select_option(label="December")
    page.get_by_label("Group moments").select_option(label="Off")
    expect(month).to_have_value("12")
    page.get_by_role("button", name="Search", exact=True).click()
    expect(page).to_have_url(re.compile(r"/review\?run_id=[\da-f-]+$"))
    run_url = page.url
    expect(page.get_by_text("130 of 130 selected", exact=False)).to_be_visible()
    expect(page.get_by_text("Page 1 of 2", exact=True)).to_be_visible()
    images = page.locator(".review-grid img")
    images.nth(2).scroll_into_view_if_needed()
    page.wait_for_function(
        """() => {
            const images = [...document.querySelectorAll(".review-grid img")].slice(0, 3);
            return images.length === 3 && images.every(image => image.naturalWidth > 0);
        }"""
    )

    page.get_by_role("checkbox", name="Select photo 1", exact=True).uncheck()
    page.get_by_role("button", name="Next page").click()
    expect(page.get_by_text("Page 2 of 2", exact=True)).to_be_visible()
    page.get_by_role("button", name="Previous page").click()
    expect(page.get_by_text("Page 1 of 2", exact=True)).to_be_visible()
    expect(page.get_by_text("129 of 130 selected", exact=False)).to_be_visible()
    expect(page.get_by_role("checkbox", name="Select photo 1", exact=True)).not_to_be_checked()
    page.get_by_role("checkbox", name="Select photo 2", exact=True).uncheck()
    page.get_by_label("Filter").select_option("deselected")
    page.get_by_role("button", name="Apply view").click()
    expect(page.get_by_text("128 of 130 selected. 2 shown by filter.")).to_be_visible()

    page.get_by_label("Sort").select_option("random")
    page.get_by_label("Filter").select_option("all")
    page.get_by_role("button", name="Apply view").click()
    page.get_by_role("button", name="Next page").click()
    expect(page.get_by_text("Page 2 of 2", exact=True)).to_be_visible()
    order = _grid_order(page)
    assert len(order) == 10
    page.reload()
    assert _grid_order(page) == order
    page.get_by_role("button", name="Shuffle again").click()
    expect(page.get_by_text("Page 2 of 2", exact=True)).to_be_visible()
    assert _grid_order(page) != order

    page.get_by_label("Filter").select_option("selected")
    page.get_by_role("button", name="Apply view").click()
    page.get_by_role("link", name=re.compile("^Preview photo")).first.click()
    expect(page.get_by_role("heading", name="Photo preview")).to_be_visible()
    preview_url = page.url
    page.get_by_role("link", name="Next photo").click()
    assert page.url != preview_url
    page.get_by_role("link", name="Previous photo").click()
    expect(page).to_have_url(preview_url)
    page.get_by_role("button", name="Deselect this photo").click()
    expect(page).to_have_url(preview_url)
    expect(page.get_by_role("button", name="Select this photo")).to_be_visible()
    page.get_by_role("link", name="Back to gallery").click()
    expect(page.get_by_text("127 of 130 selected", exact=False)).to_be_visible()

    page.set_viewport_size({"width": 390, "height": 844})
    page.goto(run_url)
    expect(page.get_by_role("heading", name="Review photos")).to_be_visible()
    assert page.evaluate(
        "document.documentElement.scrollWidth <= document.documentElement.clientWidth"
    )

    # Leaving the grid first avoids bringing lazy thumbnails into view during sign-out.
    page.goto(f"{gallery_url}/")
    page.get_by_role("button", name="Sign out").click()
    expect(page).to_have_url(f"{gallery_url}/login")
    page.goto(run_url)
    expect(page).to_have_url(f"{gallery_url}/login")
    diagnostics = f"Failed HTTP responses: {failed_responses}"
    assert not csp_violations, f"CSP violations: {csp_violations}\n{diagnostics}"
    assert not console_errors, f"Console errors: {console_errors}\n{diagnostics}"
    assert not page_errors, f"Page errors: {page_errors}\n{diagnostics}"

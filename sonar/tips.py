"""Short interview prep shown on each job page, by role category. Static text, no AI
call, so it costs nothing per page view."""

COMMON = [
    "Read the post again the night before and note the two or three things they asked for. Have one example ready for each.",
    "Look up the company's product and use it if you can. One specific observation beats general praise.",
    "Prepare a 60-second answer to \"tell me about yourself\" that ends with why this role.",
    "Ask one real question at the end, about the team's work or what the first month looks like.",
]

BY_ROLE = {
    "software": ["Expect a coding round: practise arrays, strings, hashing and simple graphs out loud.",
                 "Be ready to walk through one project: what you built, a bug you fixed, what you'd change."],
    "data": ["Expect SQL: joins, GROUP BY, window functions. Practise writing them without running them.",
             "Have one analysis ready where a number changed a decision, even in a college project."],
    "product": ["Expect a product question: improve an app you use, or pick a metric for a feature.",
                "Structure answers: user, problem, options, trade-off, how you'd measure it."],
    "design": ["Bring a portfolio with two or three case studies: problem, process, what changed.",
               "Be ready to critique an app you use daily, kindly and specifically."],
    "marketing": ["Know the company's channels: what they post, where, and one idea to try.",
                  "Have a campaign or content piece you made, with whatever numbers you have."],
    "growth": ["Pick one funnel step you'd improve and how you'd test it.",
               "Be comfortable with basic numbers: conversion rates, cohorts, CAC."],
    "sales": ["Expect a role-play: sell them a pen, or their own product. Ask questions before pitching.",
              "Show you can handle no: a story where you kept going after a rejection helps."],
    "business": ["Expect a guesstimate or a short case. Think out loud and state your assumptions.",
                 "Know the company's business model in one sentence."],
    "operations": ["Expect process questions: how you'd organise something messy, with an example.",
                   "Excel or Sheets comfort matters: lookups, pivots, simple formulas."],
    "finance": ["Revise the basics: the three statements, working capital, simple valuation.",
                "Have a view on one recent business news story and why it matters."],
    "consulting": ["Practise case interviews: profitability, market sizing, market entry.",
                   "Be structured and summarise before you dive in."],
    "hr": ["Expect questions on how you'd source, screen and keep candidates warm.",
           "Know basic tools: LinkedIn search, a simple tracker, scheduling."],
    "content": ["Have two or three writing samples ready, ideally in their style.",
                "Expect a short writing task; ask who the reader is before you start."],
}


def tips_for(role_category: str) -> list[str]:
    return BY_ROLE.get(role_category or "", []) + COMMON

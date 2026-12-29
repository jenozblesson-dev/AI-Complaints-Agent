# AI Complaints Agent

**An AI agent for a pensions and investments company. It reads a client's complaint, finds out what happened, and prepares the case for a person to decide.**

Part of [my portfolio](https://jenozblesson-dev.github.io/#complaints) of AML and AI projects.

![The list of complaints, with the next deadline and who must act](screenshots/home-page.png)

> This is a personal project and a trial version. The company, Fernhaven Wealth, and its staff, clients and complaints are made up. The agent makes mistakes. It is not financial or legal advice.

## The problem

Every complaint has fixed deadlines. Before anyone can decide, somebody must look through payments, charges and calls, compare them with the company's rules, and write a letter.

The agent does this preparation, and shows its evidence. The person can check it and decide.

## What it does

- **Logs the complaint.** It finds the client, sets the deadlines and sends an acknowledgement.
- **Plans its own steps.** It chooses what to look at next, such as payments, charges, calls or a company rule.
- **Asks when something is missing.** It can send the client a question, or ask a colleague for a record.
- **Suggests an outcome.** Each finding has a link to its evidence. Fixed rules work out the money, not the AI model.
- **Drafts the letter** to the client.

<img src="how-the-agent-works.png" width="760" alt="Flow chart: a complaint arrives, the AI model reads it, the agent plans and does its steps in a loop, fixed rules work out the money, and then the agent closes a simple case or a person decides">

**What a person decides:** every case with an offer of money, and every case that isn't simple. The agent may close only a simple case without a payment, and a manager checks the first one and every fifth one. Paying back a wrong charge of up to 50 pounds can be switched on, but this was only tested with a stand-in for the AI model.

## See it work

**The steps that the agent chose, with its reasons**

![The four steps that the agent chose on one complaint, with its reasons](screenshots/how-the-agent-worked.png)

**The outcome it suggested, with the evidence beside it**

![A suggested outcome, with the evidence beside it](screenshots/suggested-outcome.png)

## Results

Tested once on 10 new complaints. It found the right client, the deadlines and the money every time, and it noticed every message about danger. It suggested the right outcome in 5 of 8 complaints, so it did not reach its target. This is why it is a trial version.

## Limitations

- **It can suggest the wrong outcome,** or mix up the type of complaint. A person must check it.
- **It can miss a personal data problem.** This happened once in the test.
- **It sometimes asks a question that isn't needed.** Step 3 in the picture above is an example.
- **It uses a small AI model,** so that it fits on a laptop. The 10 test complaints took 15 minutes.
- **It is a demo on one computer.** No real email is sent, and "today" is always 4 January 2027.

## At a glance

| | |
| --- | --- |
| **Type** | AI agent. It plans, does a step, reads the result, and plans again |
| **AI model** | Google's Gemma 4 (`gemma4:e4b`), an open model |
| **Built with** | Python, FastAPI, SQLite and plain web pages |
| **Runs on** | A Windows laptop, with Ollama. No paid service, and no internet after the first download |

## Part of one company

This app is one of six for the same made-up company, Fernhaven Wealth. Five of them pass news to each other, with the CRM in the middle.

![The apps in order: a new client applies in the CRM, Policy admin opens the account, Payments matches the money, the client signs in to the Client portal, the Complaints agent handles a complaint, and the CRM shows the news from all of them](screenshots/apps-together.png)

When a client asks to take money out in the portal, Policy admin handles the request and Payments sends the money.

All five run together on my laptop. This download runs on its own, and practice data takes the place of the other apps.

## My other projects

| Project | What it does |
| --- | --- |
| [Company assistant](https://github.com/jenozblesson-dev/AI-RAG-Assistant) | Answers staff questions from the company's documents, and shows the source |
| [CRM](https://github.com/jenozblesson-dev/AI-CRM) | Keeps one record for each client, reads papers and takes on new clients |
| [Policy admin](https://github.com/jenozblesson-dev/AI-Policy-Admin) | Keeps the accounts, withdrawals and charges, and the money laundering reviews |
| [Payments](https://github.com/jenozblesson-dev/AI-Payments) | Matches money that arrives, and sends money out |
| [Client portal](https://github.com/jenozblesson-dev/AI-Client-Portal) | Clients see their account and send requests |
| [UK AML language model](https://github.com/jenozblesson-dev/AI-UK-AML) | A small language model about UK money laundering rules, trained from scratch. A separate project |

## Run it on your own computer

You need Windows, Python 3.13 and [Ollama](https://ollama.com/).

1. Download this repository.
2. Get the AI model: `ollama pull gemma4:e4b`. This is a download of several gigabytes.
3. In the folder `App/Programs`, run `python -m venv .venv` and then `.venv\Scripts\pip install -r requirements.txt`.
4. Double-click `Start complaints agent.bat`. On the first start, one button creates the made-up accounts and shows their passwords once.
5. Sign in as `complaints` and press "Add the practice emails". The agent then works through 20 made-up emails.

To see how a case is decided, sign in as `handler1`. To approve it, sign in as `teamleader`.

## Sources and licence

Contains public sector information licensed under the [Open Government Licence v3.0](https://www.nationalarchives.gov.uk/doc/open-government-licence/version/3/). The full list of sources is in `App/Shared/CREDITS.md`. Gemma 4 is used under the Apache 2.0 licence, and is not part of this repository.

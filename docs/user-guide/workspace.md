# Workspace

The web app is one page with a slim sidebar: **New monitor**, four workspaces, your pinned items and your account. The catalogue of everything Aberration can read lives on **Sources**.

![The Monitoring workspace with a reading chosen: the sidebar on the left, the reading's chart and score on the right. This screenshot predates the catalogue's move to Sources.](../assets/product/workspace-light.webp#only-light)
![The Monitoring workspace with a reading chosen: the sidebar on the left, the reading's chart and score on the right. This screenshot predates the catalogue's move to Sources.](../assets/product/workspace-dark.webp#only-dark)

## Layout

| Area | What it holds |
| --- | --- |
| **Monitoring** | Fleet-wide monitors, their phase and alarms, templates and proposals. |
| **Sources** | The catalogue: every broker and HTTP API with its connection check and recording, and the tree of its devices, topics and readings. Choosing a row opens its Source page. |
| **Reporting** | Fleet-wide alarms, grouped by day, with filters by source, reading, time range and p-value. |
| **New monitor** | Opens a conversation in which an agent designs and tests the monitor with you, see [Design a monitor in a conversation](agents.md#design-a-monitor-in-a-conversation). **Recent designs** below the workspaces lists your newest conversations. Shown to roles that may manage monitors. |
| **Designs** | Offline tests of detection designs on stored data (the Dojo). Shown to roles that may use it. |
| **Pinned** | Your pinned readings, devices and monitors. They follow your account to every browser. |
| **Settings**, account | At the bottom of the sidebar, always in view. |

Drag the sidebar's right edge to resize it, and use **Hide sidebar** for the full width. On a phone it opens as a drawer.

## Choosing a source

Select a catalogue row on **Sources**, or a pinned reading or device from anywhere in the app, to open its **Source** page. Every source has the same header, live chart (for readings) and sticky sections:

| Section | Shows for the chosen source |
| --- | --- |
| **Monitoring** | Monitors watching its readings, and **Create monitor** pre-bound to it. |
| **Recording** | Its recording policy, push tokens or device readings. |
| **Anomalies** | Recent alarms involving its readings, with a link to open them in **Reporting**. |

The source and active section are part of the URL (`/sources?source=…`), so links, reloads and the browser's Back button keep them. **Sources** above the page title returns to the catalogue with your search, open branches and scroll as you left them. Selecting any workspace link (**Monitoring**, **Sources**, **Reporting**, **Designs**) returns to that fleet-wide workspace. Opening or closing a branch with its chevron never opens a source.

## Catalogue

Brokers contain devices, devices may contain other devices, and below them come MQTT topic levels and readings. An HTTP API is listed like a broker, with the levels of its request paths. Hover a reading for its full name and address.

Use the folder icon beside the search to narrow the tree to a shared **Collection** without changing what the main page shows, and the filter icon to keep only readings that receive values.

| Key | Action |
| --- | --- |
| ++ctrl+k++ / ++cmd+k++ | Open **Sources** and focus search, from anywhere in the app. |
| ++escape++ in search | Clear the search and return to the tree as you left it. |
| ++arrow-up++ ++arrow-down++ | Move between rows. |
| ++arrow-right++ ++arrow-left++ | Open or close a branch. |
| ++enter++ | Choose the row. |

Search matches names, identifiers, units and full MQTT paths. It never changes the open page.

## Activity

Every reading shows one circle. The fill says whether values are arriving; the colour says whether the reading needs you.

| Circle | State | Meaning |
| --- | --- | --- |
| Filled, teal | Receiving | A value arrived within three of its usual intervals. |
| Outline, teal | Waiting | Recording or a live view is on, but no fresh value arrived. |
| Outline, grey | Off | Nothing records the reading and no live view is open. |
| Red | Anomaly | A monitor raised an alarm on it in the last 24 hours. |
| Outline, amber | Problem | A running monitor watches it, but no fresh value arrives. |

A faint number beside a name counts the alarms of the last 24 hours. Devices, topics, brokers and collections show the sum over their readings, so an alarm never hides in a closed branch. The filter icon beside the search keeps only readings that receive values.

## Account and access

| Topic | How it works |
| --- | --- |
| Joining | By invitation from a member who manages members. Open the link and choose a password of at least 12 characters. |
| Sign-in | Lasts 12 hours and ends when the browser closes. **Remember this device** keeps it for 30 days. |
| Deep links | A protected link opened while signed out returns to the same page after sign-in. |
| Roles | Every member can read the shared workspace. A role adds permissions; controls a role does not cover stay hidden. |
| Agents | Programs sign in with a key instead of a password. See [Agents](agents.md). |

| Permission | Allows |
| --- | --- |
| Manage sources | Catalogue, brokers, recording and live views. |
| Manage monitors | Pipelines, templates, monitors and proposals. |
| Manage alarms | Recording and deleting alarms. |
| Use Designs | Datasets, labels, runs and experiments in the Dojo. |
| Manage members | Invitations, roles, access and agent keys. |

**Administrator** holds every permission. See [Single organization](../single-organization.md) for the full access model.

## Settings

Select your email at the bottom of the sidebar, then **Settings**. Settings open over the current page, which keeps running underneath.

| Section | Contents |
| --- | --- |
| **Account** | Who is signed in, and for members who manage members: **Members**, **Roles** and **Agents**. |
| **Appearance** | **Light**, **Dark** or **Follow system**. Saved in this browser. |
| **Catalogue** | Import and export the catalogue as one JSON document. |
| **System status** | Live collection diagnostics, database size and retention. |

The open section is part of the address, such as `/sources?settings=status`.

## Routes

| Route | Page |
| --- | --- |
| `/` | Monitoring |
| `/sources` | Sources |
| `/anomalies` | Reporting |
| `/designs` | Designs |
| `/details/:deviceId` | Recorded readings of one device |
| `/login`, `/register`, `/forgot-password`, `/reset-password` | Sign-in, invitation and password reset |

## When something is wrong

| Message | Likely cause | Action |
| --- | --- | --- |
| Login failed or unauthorized | Wrong credentials or an expired session | Sign in again, or reset the password. |
| No brokers configured yet | The catalogue is empty | Add a broker in [Sources](sources.md) or import a catalogue. |
| Telemetry request failed | The API or the database is slow or down | Check **Settings → System status**, then core and database health. |
| Monitoring start failed | A reading is not recorded as a number, or readings belong to different devices | Record the readings in Sources and start again. |

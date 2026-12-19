# Composer

The composer is where a detection design is drawn: a graph of steps from the readings on the left to the alarm on the right.

![A design in the composer: input, Despike, Robust scaling, an Isolation forest detector, calibration, the detection rule and the evidence output, with the detector's step settings open below.](../assets/product/composer-light.webp#only-light)
![A design in the composer: input, Despike, Robust scaling, an Isolation forest detector, calibration, the detection rule and the evidence output, with the detector's step settings open below.](../assets/product/composer-dark.webp#only-dark)

## Reading a design

Data flows left to right, one observation at a time. Each card is one step and names its family, its title and its operation.

| On a card | Meaning |
| --- | --- |
| Family | Input, Prepare, Combine, Normalize, Reduce, Route, Transform, Detector, Calibration, Detection rule or Evidence output. |
| Learning | **Learns continuously**, **Fitted once**, **Pretrained** or **No training**. |
| Summary | The settings that differ from their defaults. |
| Coloured dots | Ports and their data type. A features output shows how many features leave it. |

A design has one input, one calibration step, one detection rule and one output, and up to four detectors. [Steps](steps.md) lists every step.

## Build

| To | Do |
| --- | --- |
| Add a step | **Add step**, or ++a++ on the canvas. Search, then drag it in or press ++enter++. |
| Insert into a connection | Point at the connection and choose **+**. Only steps that fit are listed. |
| Reconnect | Draw a connection onto an input. It replaces the one that was there. |
| Add a detector | **Add another detector** in a detector's settings. |
| Switch a step off | **Switch off** in its menu, or ++ctrl+b++. Features pass through unchanged and its settings are kept. |
| Copy steps | ++ctrl+c++, ++ctrl+v++ and ++ctrl+d++, also between designs and browser windows. |
| Leave a note | ++n++ on the canvas. Notes are saved with the design and change nothing it computes. |
| Tidy up | **Arrange** lays out the graph in processing order. |
| Undo | ++ctrl+z++, and ++shift+ctrl+z++ to redo. |

++question++ lists every key and gesture. An unsaved design survives a reload of the same tab; **Reset** discards it.

## Settings

| Panel | Holds |
| --- | --- |
| **Step settings** | **Arrives**: connections and features coming in. **Settings**: the model, method or rule and its values. **Leaves**: where the output goes, the features that leave and the values of the last test. |
| **Monitor settings** | The alarm budget, the learning and calibration windows, **Shadow run**, and the time before the first alarm. |
| **Features** | Beside **Graph**: one row per feature a detector receives, from its reading through every step that changes it. |

Every edit is checked. The status chip reads **Valid** with the time until the first alarm can come, or the number of issues; selecting an issue opens its step.

## Templates, files and blocks

| | Scope | Use |
| --- | --- | --- |
| **Template** | A whole design with its layout | **Load template** offers the built-in starting flows and **Your templates**. **Save template** stores the current design. Shared with every member. |
| **Design file** | A whole design as `<name>.design.json` | **Download as a file** in the Save dialog; **Open a file…** or drop it on the canvas. Holds no readings. See [Design file](../reference/design-file.md). |
| **Block** | A chain of up to 16 steps | **Save as block** in a step's menu. Listed below the steps in **Add step**. Adding one copies its steps into the design. |

Starting a monitor never requires saving a template.

## Test on history

**Test** runs the design as it stands over recorded values, with the same alignment, learning and scoring as a live monitor. Nothing reaches Monitoring or Reporting. It needs the **Use Designs** permission.

1. Choose **Values**: the last 24 hours, 7 days or 30 days of the chosen readings, or a dataset from Designs.
2. **Run test**. The test keeps running while you edit.
3. Read the result: learning time, every alarm as a red line, labels as bands, and the scores against the boundary.

**Test again** after a change shows the previous figure under each figure that differs. **Values in the last test** in step settings shows what a sample of observations looked like going into and out of each step. The dataset and runs appear in [Designs](dojo.md).

## Proposals

A design can arrive as a proposal: an [agent](agents.md), or a member through the API, hands it in with a reason instead of starting it. Waiting proposals appear under **Proposals** on the Monitoring page.

| On a proposal | |
| --- | --- |
| Card | Who proposed it and when, what it **Watches**, the **Evidence** and the **Limits** its author gave, and whether it was tested on history. |
| **Review** | Opens it in the composer, where it can be changed like any design. Steps that differ from a running monitor are marked. |
| **Start monitoring**, **Start in shadow** | Starts the monitor and accepts the proposal. |
| **Decline** | Turns it down, with an optional note for its author. |

Deciding on a proposal needs the permission to manage monitors.

## Start

**Start monitoring** checks the design, claims its readings and starts the monitor. An overlay shows the current step and stays across navigation and reload. A failed start names the problem and returns to the design, which stays editable.

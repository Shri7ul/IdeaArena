# NudgeQueue
> A zero-app, instant virtual queue manager that replaces physical campus service desk lines with dynamic wait-time tracking.

**Final score (fresh judge):** 68.0/100  ·  **Moderator score (last round):** 78.2/100  ·  **Fresh judge verdict:** borderline

## Problem
At many campus service desks, students must wait in physical lines that can last 10-30 minutes, causing missed classes and crowding, while administrators lack real-time visibility.

## Solution
NudgeQueue provides a lightweight, QR-code-driven virtual queue where students scan a code with their mobile browser, enter credentials, and track live position updates and active-tab alerts via WebSockets.

## USP
Combines friction-free mobile browser onboarding via QR codes with a deterministic moving-average wait-time engine that requires zero historical training data.

**Value proposition:** Cuts effective student waiting time by eliminating physical lines, while giving staff immediate insight into queue length to reduce desk idle time.

## Target users
- Undergraduate students submitting registrar documents
- Graduate students visiting library help desks
- Campus administrative staff managing service desks

## Architecture
Client-server model using React frontend for students and a minimal CLI/admin page for staff, FastAPI backend managing REST and WebSocket endpoints, with an in-memory Python dictionary store for real-time queue state and SQLite for audit logging.

## Tech stack
- Frontend: React with hooks
- Backend: Python FastAPI with WebSockets
- State Management: In-memory Python dictionary for live queue state
- Database: SQLite for historical logging
- QR Generation: Python qrcode library

## MVP Scope
- Generate static QR codes linking to desk virtual queues
- Student frontend to scan QR code, enter ID, and join queue
- Minimal staff CLI or web page to call next student and mark completion
- Moving-average wait time estimation updated on each service completion
- Real-time queue position and wait time updates via WebSocket with active-tab alerts
- Basic error handling and fallback UI for WebSocket disconnections

## Pitch
University service desk lines waste hours of student productivity. NudgeQueue eliminates physical crowding without forcing students to download another app by letting them scan a QR code to join a live virtual queue with real-time browser updates. Built using FastAPI, React, and an in-memory queue state engine within 36 hours, NudgeQueue is technically feasible and instantly deployable.

## Judge Q&A
### Q1: Does the idea include a working demo?
**A:** No evidence of a completed demo is present; only MVP scope and tech stack are described.
_Not evidenced in the idea — verify or add proof._

### Q2: How accurate is the wait-time engine?
**A:** It uses a deterministic moving-average updated on each completion, but no accuracy data or testing is shown.
_Not evidenced in the idea — verify or add proof._


## Remaining risks
- WebSocket instability and simple auth may fail under load
- Staff adoption and QR placement unvalidated
- No proof of functional end-to-end system
- Wait time estimation accuracy limited by simple moving average model
- WebSocket connection instability during demo
- Potential security and spam risks from simple ID authentication
- Campus staff adoption and physical QR code placement remain unvalidated

## Unverified claims / assumptions
- Assume an average student saves 10-15 minutes per visit.
- Assume QR codes can be placed at campus service desks without institutional approvals.
- Assume students and staff will prefer browser-based QR queues over existing methods.

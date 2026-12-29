# 0040: A company can register only once; routing without the Away switch

- **Status:** Accepted (Aarti, 2026-12-29). Kiran reviews (a new table without RLS).

## Context

Testing showed that the same company could register twice, which gave two separate accounts.
Aarti also asked to remove the Available/Away switch from every dashboard as unnecessary.

## Decision

### One registration per company

1. A new table, `company_directory`, holds the **compared name** and the tenant id. Like
   `user_directory`, it has **no RLS** (decision 0005 lists it). Registration has to check it
   before the new company exists, across all companies. It holds no other data.
2. **Compared name.**
   - Only letters and digits are compared, in any case. "Acme Pvt. Ltd", "ACME pvt ltd" and
     "acme-pvt-ltd" are the same company.
   - "Acme" and "Acme Labs" are different companies.
   - Company suffixes ("Ltd", "Inc") are not removed. That could join different companies.
3. **What registration answers.**
   - A taken name: `400` on `company_name`, "A company with this name is already registered. If
     it is yours, ask its owner to add you as a teammate."
   - A name without letters or digits: `400`, "Enter a company name with letters or numbers."
4. Two sign-ups at the same moment are stopped by the table's unique key, with the same message.
5. **Companies registered before this change** are not in the directory. `tenants` is under RLS,
   so a migration cannot copy them. On the new Railway database there are only a few. They are
   added when the PixelVyne console manages companies, or by support.

### Routing without the Away switch (decision 0035 update)

1. The dashboard no longer shows Available/Away.
2. A handed-over chat goes at once to a specialist of its query type who has the **dashboard
   open**, meaning it checked in within 2 minutes. Among them it goes to the one with the fewest
   open chats.
3. If nobody has the dashboard open, the chat waits in the type's queue, where every specialist
   of the type can take it (as before).
4. The `available` field and `PUT /v1/auth/me/availability` stay for older clients, but no
   longer decide anything. The dashboard keeps sending its check-in (heartbeat).

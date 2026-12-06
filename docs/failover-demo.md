# Failover-demo

8 klienter med den officielle OpenAI-klient i 20 s, halvdelen med streaming. Aliaset `smart` = primary → secondary → local (alle falske udbydere). Primary tages ned via fejlsimulatoren undervejs.

**Forespørgsler: 1637, fejl set af klienterne: 0 (100.00 % succes).**

| Sekund | Primary er | Forespørgsler | Fejl | primary | secondary | local | p50 latency (ms) | p99 latency (ms) |
|---:|---|---:|---:|---:|---:|---:|---:|---:|
| 0 | healthy | 8 | 0 | 8 | 0 | 0 | 516 | 562 |
| 1 | healthy | 79 | 0 | 79 | 0 | 0 | 78 | 125 |
| 2 | healthy | 87 | 0 | 87 | 0 | 0 | 93 | 188 |
| 3 | healthy | 92 | 0 | 92 | 0 | 0 | 78 | 125 |
| 4 | healthy | 87 | 0 | 87 | 0 | 0 | 93 | 141 |
| 5 | down (connection refused) | 88 | 0 | 4 | 84 | 0 | 93 | 156 |
| 6 | down (connection refused) | 85 | 0 | 0 | 85 | 0 | 94 | 140 |
| 7 | down (connection refused) | 79 | 0 | 0 | 79 | 0 | 94 | 157 |
| 8 | down (connection refused) | 75 | 0 | 0 | 75 | 0 | 94 | 156 |
| 9 | down (connection refused) | 80 | 0 | 0 | 80 | 0 | 94 | 156 |
| 10 | hangs (timeouts) | 72 | 0 | 0 | 72 | 0 | 109 | 157 |
| 11 | hangs (timeouts) | 81 | 0 | 0 | 81 | 0 | 93 | 688 |
| 12 | hangs (timeouts) | 85 | 0 | 0 | 85 | 0 | 94 | 156 |
| 13 | hangs (timeouts) | 78 | 0 | 0 | 78 | 0 | 94 | 687 |
| 14 | hangs (timeouts) | 75 | 0 | 0 | 75 | 0 | 109 | 156 |
| 15 | healthy again | 79 | 0 | 0 | 79 | 0 | 94 | 187 |
| 16 | healthy again | 97 | 0 | 77 | 20 | 0 | 78 | 157 |
| 17 | healthy again | 100 | 0 | 100 | 0 | 0 | 78 | 140 |
| 18 | healthy again | 101 | 0 | 101 | 0 | 0 | 78 | 125 |
| 19 | healthy again | 109 | 0 | 109 | 0 | 0 | 78 | 94 |

Circuit breaker for primary (tid i sekunder fra start):

-   5.1 s → `open`
-   7.2 s → `half_open`
-   7.2 s → `open`
-   9.2 s → `half_open`
-   9.2 s → `open`
-  11.2 s → `half_open`
-  11.7 s → `open`
-  13.7 s → `half_open`
-  14.2 s → `open`
-  16.3 s → `half_open`
-  16.3 s → `closed`

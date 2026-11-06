# Caching strategies and their testing/benchmarking in computing systems

## Executive Summary
Caching strategies span write policies (cache-aside, read-through, write-through, write-back, write-around), eviction algorithms (LRU, LFU, FIFO, MRU, LIFO, CLOCK, 2Q, ARC, TinyLFU), and operational techniques such as cache warming and adaptive caching, with the choice of combination determining hit rate, latency, and consistency trade-offs. Testing and benchmarking rely on metrics such as hit rate, MPKI, expected cache latency, throughput, and cache efficiency, increasingly supplemented by simulators and workload-driven comparative evaluations. Recent evidence complicates conventional wisdom: hit ratio alone can mislead, and research shows that increasing hit ratio can even hurt cache throughput, pushing practitioners toward time-based and workload-aware evaluation.

## Background & Context
Caching exists to bridge the speed gap between fast processors and slower memory or backend stores, and its performance has long been measured through hits and misses, which "create constraints to system performance" (Cache performance measurement and metric - Wikipedia). Over decades, system designers have developed a rich family of replacement policies—from simple FIFO and LRU to approximate implementations like CLOCK, which uses a circular buffer and reference bit to approximate LRU with less overhead (Cache Replacement Policies Explained for System Performance | Aerospike). Modern systems add multi-queue and admission-filtering designs such as 2Q and TinyLFU, the latter combining an LFU admission policy with an LRU eviction policy in a two-tiered approach used in caches such as Caffeine for Java (Aerospike). Because cache behavior is highly workload-dependent, benchmarking—measuring miss rates, latency, and throughput under realistic access patterns—has become essential, and the historical evolution of benchmarking in computer systems underscores its role in validating such design choices (Relevance and Evolution of Benchmarking in Computer Systems, 2025).

## Current State & Key Findings
Contemporary practice treats caching as a multi-dimensional design space: write strategies (cache-aside, read-through, write-through, write-back, write-around) are paired with eviction policies and invalidation mechanisms according to requirements, with guidance tables mapping needs like high consistency to write-through plus LRU/TTL and fast writes to write-back plus LFU/FIFO (Choosing the Right Cache Strategy - DEV Community). Eviction policy selection is recognized as decisive for hit rates and memory efficiency, with LRU, LFU, FIFO, MRU, and two-layer caching each carrying distinct strengths and costs—LFU offers predictability but incurs high tracking overhead and needs tie-breaking, while FIFO is simple but ignores access frequency (Cache Eviction Policies | System Design Interview). Comparative research implements LRU, LFU, FIFO, MRU, LIFO, CLOCK, and ARC behind a single Policy interface exposing on_access, on_insert, on_remove, and containment checks, enabling controlled evaluation across workloads (Comparative Evaluation of Cache Replacement Algorithms | IJSRT Journal). On the measurement side, standard metrics include hit rate (hits ÷ total accesses), MPKI (misses per thousand instructions), and expected cache latency computed as (hit rate × hit latency) + (miss rate × miss latency) (CS181CA Cache Performance lecture), while cache simulators track events such as accesses and misses and are expected at minimum to measure miss counts and miss rates (A Survey of Cache Simulators). Operational techniques also matter: cache warming preloads critical or frequently accessed data after deployment or during off-peak hours so the first user avoids cold-start delays (Cache Warming Explained | Aerospike), and adaptive caching dynamically adjusts policies based on real-time access patterns, as in PostgreSQL's buffer manager (Caching Essentials | Dr. Yaroslav Zhbankov).

## Analysis & Implications
The findings reveal a tension between simplicity and adaptivity: classical policies (LRU, FIFO) remain popular for predictability and low overhead, while hybrid and adaptive designs (TinyLFU, ARC, SBAR-like adaptive replacement) extract higher hit rates at the cost of complexity—yet ML-based approaches such as LeCaR were noted to outperform only static strategies like LRU and LFU while being expensive to implement (Driving Cache Replacement with ML-based LeCaR). Benchmarking methodology is itself under scrutiny: hit ratio "fails in two instances: small gains with high throughputs and big gains with small throughputs," making time-saved-per-request a more reliable indicator of cache value (Drop hit ratio as cache measure, now!), and formal analysis shows increasing hit ratio can hurt cache throughput (Why increasing the hit ratio can hurt cache throughput, 2026). This implies that evaluation should combine hit/miss metrics with latency, throughput, and cache efficiency (the ratio of miss latency to hit latency, per the cds-caching metrics guide) and use simulators or policy-interface testbeds for controlled comparisons. Future trends point toward adaptive, workload-shaped policies and warming strategies that anticipate demand during traffic spikes (Understanding Cache Warming for Improved CDN Performance - CacheFly), alongside continued maturation of benchmarking as a discipline.

## Conclusion
Effective caching requires co-designing write strategy, eviction policy, and invalidation approach against explicit requirements, then validating choices with workload-realistic benchmarks rather than hit rate alone. Key takeaways: prefer time-based and throughput-aware metrics, test multiple policies behind a common interface, and consider warming and adaptive techniques for latency-sensitive systems. Actionable insight: instrument caches with hit rate, MPKI, expected latency, and cache efficiency, and re-evaluate policies as workloads evolve.

## Sources
1. Cache Replacement Policies Explained for System Performance | Aerospike
   https://aerospike.com/blog/cache-replacement-policies
2. Caching Essentials: Types, Strategies, and Best Practices | by Dr. Yaroslav Zhbankov | Medium
   https://medium.com/@yaroslavzhbankov/caching-essentials-types-strategies-and-best-practices-459493cc47d9
3. Caching Series: Eviction Policies Explained | Nikhil Garg posted on the topic | LinkedIn
   https://www.linkedin.com/posts/nikhilgarg-dev_caching-series-when-cache-space-runs-out-activity-7349399611289030656-LH0e
4. Caching Strategies: Cache-Aside, Write-Through & Eviction
   https://mechanicalsnail.com/posts/caching
5. Cache Eviction Policies | System Design Interview | LRU LFU FIFO TTL
   https://www.youtube.com/watch?v=ZqI7i3v4baQ
6. Comparative Evaluation of Cache Replacement Algorithms for Time-Bounded Stale-Tolerant Data Workloads | IJSRT Journal
   https://www.ijsrtjournal.com/article/comparative-evaluation-of-cache-replacement-algorithms-for-time-bounded-stale-tolerant-data-workloads
7. Choosing the Right Cache Strategy: Writing, Eviction, and Invalidation Based on Your Requirements - DEV Community
   https://dev.to/nk_sk_6f24fdd730188b284bf/choosing-the-right-cache-strategy-writing-eviction-and-invalidation-based-on-your-requirements-45md
8. Cache performance measurement and metric - Wikipedia
   https://en.wikipedia.org/wiki/Cache_performance_measurement_and_metric
9. A Survey of Cache Simulators
   https://iitdh.ac.in/rajshekar.k/papers/Survey_Of_Cache_Simulators.pdf
10. Lab tomorrow: HW2 office hours!
    https://cs.pomona.edu/classes/cs181ca/lectures/lec21-cache-performance.pdf
11. cds-caching/docs/metrics-guide.md at main · mikezaschka/cds-caching · GitHub
    https://github.com/mikezaschka/cds-caching/blob/main/docs/metrics-guide.md
12. Cache Hit Rate: What It Measures and When It Misleads | Aerospike
    https://aerospike.com/blog/cache-hit-rate
13. Performance evaluation of virtual memory page sizes and ...
    https://kth.diva-portal.org/smash/get/diva2:1985698/FULLTEXT01.pdf
14. Drop hit ratio as cache measure, now!
    https://medium.com/pipedrive-engineering/drop-hit-ratio-as-cache-measure-now-98970238dbbf
15. Cache Warming Explained: Benefits, Pitfalls, and Alternatives | Aerospike
    https://aerospike.com/blog/cache-warming-explained
16. How to Implement Cache Warming Strategies
    https://oneuptime.com/blog/post/2026-01-30-cache-warming-strategies/view
17. Caching Essentials: Types, Strategies, and Best Practices | by Dr. Yaroslav Zhbankov | Medium
    https://medium.com/@yaroslavzhbankov/caching-essentials-types-strategies-and-best-practices-459493cc47d9
18. Driving Cache Replacement with ML-based LeCaR
    https://www.usenix.org/system/files/conference/hotstorage18/hotstorage18-paper-vietri.pdf
19. Understanding Cache Warming for Improved CDN Performance - CacheFly Content Delivery Network
    https://www.cachefly.com/news/cache-warming-and-its-impact-on-user-experience
20. Effective Shaping of Cache Behavior to Workloads
    https://yanniss.github.io/adapt-TR2006.pdf
21. Why increasing the hit ratio can hurt cache throughput (2026)
    https://doi.org/10.1007/s11134-026-09986-1
22. Cache, process and forward in Information-centric networking (2016)
    https://doi.org/10.70675/466cd77ezed40z4bf4za361z346b025e2945
23. Relevance and Evolution of Benchmarking in Computer Systems: A Comprehensive Historical and Conceptual Review (2025)
    https://doi.org/10.3390/computers14120516
24. LLMs in Cloud: A Discussion on Architecture, Orchestration, and Inference (2026)
    https://doi.org/10.48550/arxiv.2610.33475
25. Guiding microservices decomposition through performance and modularity analysis (2025)
    https://doi.org/10.47749/t/unicamp.2025.1519548
26. Simple is better? HPC-enabled neural architecture search for energy demand forecasting
    https://openalex.org/W7224733541
27. Frontiers of Information Access Experimentation for Research and Education (Dagstuhl Seminar 23031) (2023)
    https://doi.org/10.4230/dagrep.13.1.68
28. Why increasing the hit ratio can hurt cache throughput (2026)
    https://doi.org/10.1007/s11134-026-09986-1
29. Cache, process and forward in Information-centric networking (2016)
    https://doi.org/10.70675/466cd77ezed40z4bf4za361z346b025e2945
# Architecture

```
        HOST                        PCIe                    CARD (OpenWrt from RAM)
  ┌────────────────┐                                    ┌───────────────────────────┐
  │ octnic         │   BAR2 window (64 MiB)             │ octshm_card               │
  │ oct0 / oct1    │◄───── shared-memory rings ────────►│  per-port rings           │
  │ (netdevs)      │                                    │  DPI RX engine            │
  │                │   TX: host PIO into BAR window     │  XAUI tap (packet_type)   │
  │                │   RX: card DPI DMA into host RAM   │                           │
  └────────────────┘                                    │ octcarrier                │
                                                        │  xaui0/xaui1 TX un-gate   │
                                                        └─────────────┬─────────────┘
                                                                      │ XAUI + DAC
                                                                      ▼  peer 10 GbE
```

## The channel: PEM inbound windows

The card exposes its DRAM to the host through the Octeon **PEM** inbound BARs. The OEM
boot-app never programmed them, so both BARs read all-`0xFF` (the "BAR wall"). Programming
`PEMX_P2N_BARx_START` + `PEMX_BAR1_INDEXx` from the card (u-boot `write64`, or from the
kernel module) maps card physical memory into the host's BAR2: a plain memory window, no
firmware involved.

## Shared-memory NIC (`octshm`)

The BAR2 window holds, per port, a fixed layout: a **control page** (magic, version,
ready/heartbeat, ring producer/consumer indices, DMA bases, temp), a **TX descriptor
ring**, an **RX descriptor ring**, and packet buffers.

- **Ring format** is virtio-style: fixed-size (128-slot) rings with a **phase bit** per
  slot (`(index >> 7) & 1`) so producer and consumer can tell a fresh slot from a stale one
  without a lock (`lockfree=1`).
- **Per-port regions.** With `ports=2` each port gets its own 4 MiB region and its own
  `PEMX_BAR1_INDEX` (IDX0 → port0, IDX1 → port1). A single 8 MiB allocation is **not**
  used — it exceeds the buddy allocator `MAX_ORDER` (top order-10 = 4 MiB) and fails; two
  4 MiB allocations mapped to consecutive BAR index windows look contiguous to the host.

### RX (card → host) — DMA

The card's **DPI** (DMA Packet Interface) engine copies received frames into host memory.
In **`hrx`** mode the card DPI-writes an 8-byte `{len, phase}` header + the frame into a
host-RAM RX pool; the host reads the header locally (no per-frame MMIO descriptor read
across PCIe), which is what lifts RX to **8.1–8.8 Gb/s**. The card's eight POW-group RX IRQs
are spread over cpu2-7 so RX capture runs on six cores while the two zero-copy TX workers
keep cpu0-1. See [DMA-DESIGN](DMA-DESIGN.md).

### TX (host → card) — PIO fill + in-order copy

The host posts frames by writing directly into the BAR2 TX buffer (write-combining), with a
CAS-claimed slot + per-slot TX phase so multiple host TX queues (`ntxq`) can fill the single
ring in parallel; the card drains by phase. On the card side two workers
copy the slots in parallel and transmit them in ring order (`zc=0`, default). The older `zc=1` mode is
**zero-copy**: instead of allocating a 9 KB skb and `memcpy`-ing the window slot into it, the
worker copies only the 64 B of L2-L4 headers linear and hands PKO a **frag pointing straight
at the window slot**, so the NIC DMA-gathers the payload with no big alloc and no payload
copy. That removes the per-frame CPU wall and takes TX to **line-rate 10 GbE** (see
[PERFORMANCE](PERFORMANCE.md)), **but it corrupts data**: the slot is released before PKO has read
it, and ring depth (128) does not guarantee the host will not overwrite it first. Do not use it. (The *inbound-DPI* variant — card DMA-*reads* host
RAM — is a different path and stays off: read-latency-bound, slower than PIO fill.)

## XAUI uplink (`octcarrier`)

The card bridges each shared-memory ring to a physical XAUI port. On the QLogic DAC the
Vitesse PHY keeps the XAUI TX gated until `cvmx_helper_link_set(ipd_port, up)` is called;
`octcarrier` does exactly that for `xaui0` (`ipd_port=0`) and `xaui1` (`ipd_port=16`). Each
port maps 1:1 to a host netdev, like the OEM 2-port LiquidIO.

## Host driver (`octnic`)

`octnic` auto-discovers the card (PCI `177d:0092`), maps the BAR2 window, verifies the
per-port magic, and registers `oct0`/`oct1`. It carries the port pointer in `netdev_priv`,
runs `rxthreads` parallel RX drain kthreads per port, and registers an hwmon device carrying
the card temperatures and an estimated card power draw. `base=0` (default) means no
hard-coded address — `modprobe octnic ports=2` just works.

## Boot (`octboot`)

`octboot` is the host bootloader: Secondary Bus Reset → restore BARs → wait for the card's
u-boot to program its window → push the ~21 MiB OpenWrt image into card DRAM over BAR2 (with
a word-fix pass for write-combining corruption) → the card's `bootcmd` boots it → poll BAR2
for the NIC heartbeat (magic + card_ready). No serial. Provisioning of the persistent
u-boot env is described in [FLASHING](FLASHING.md).

## Not implemented

- **Inbound-DPI TX** — the card-DMA-reads-host-RAM variant is read-latency-bound and loses to
  PIO fill; TX uses PIO fill + a copy on the card.
- **Flashing the card OS** — the NIC image is pushed into DRAM at every boot, never written to
  the card's flash. The one permanent write is the u-boot env in NAND (see [FLASHING](FLASHING.md)).
- **Serial-free *first* install** — the one-time u-boot provisioning still needs the serial
  cable (u-boot PCI-console injection was prototyped and dropped).

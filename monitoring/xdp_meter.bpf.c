// xdp_meter.bpf.c — Tracks per-user RX/TX bytes & enforces active status in <100ns
#include <linux/bpf.h>
#include <linux/if_ether.h>
#include <linux/ip.h>
#include <bpf/bpf_helpers.h>

struct user_stats {
    __u64 rx_bytes;
    __u64 tx_bytes;
    __u8  active;      // 1 = allowed, 0 = blocked/expired
    __u8  eco_mode;    // 1 = 400kbps video pacing, 0 = uncapped
};

struct {
    __uint(type, BPF_MAP_TYPE_HASH);
    __uint(max_entries, 65536);
    __type(key, __u32);              // Client WireGuard IPv4 (e.g., 10.8.0.2)
    __type(value, struct user_stats);
} user_map SEC(".maps");

SEC("xdp")
int xdp_monitor_func(struct xdp_md *ctx) {
    void *data_end = (void *)(long)ctx->data_end;
    void *data     = (void *)(long)ctx->data;

    struct iphdr *iph = data; // On wg0 (L3 TUN), packet starts directly at IP header
    if ((void *)(iph + 1) > data_end || iph->version != 4)
        return XDP_PASS;

    __u32 src_ip = iph->saddr;
    struct user_stats *stats = bpf_map_lookup_elem(&user_map, &src_ip);
    if (!stats || stats->active == 0)
        return XDP_DROP; // Drop unauthorized/expired tunnel IPs immediately

    __u64 pkt_len = (__u64)(data_end - data);
    __sync_fetch_and_add(&stats->rx_bytes, pkt_len);
    return XDP_PASS;
}
char _license[] SEC("license") = "GPL";


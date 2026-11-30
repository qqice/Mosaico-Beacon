#pragma once
#include "mosaico_nand_store_model.h"
#include "mosaico_gauge_contrast_model.h"
#include <cstring>

// Read-only compatibility for the original journal pages. Raw pages are never
// rewritten by this firmware, and none of the old forward protocols are used.
namespace mosaico_legacy_cold {
namespace nand = MosaicoNandStore::Model;
namespace bytes = mosaico_gauge_scale_journal;
using Pages = std::array<nand::Page,4>;
using Digest = std::array<uint8_t,32>;
using Mac = std::array<uint8_t,6>;
enum class Status { Missing, Paired, Blocked };
struct Record {
    const uint8_t* binding = nullptr;
    uint32_t generation = 0;
    uint64_t epoch = 0;
    uint32_t sequence = 0;
    uint8_t phase = 0;
    Digest fingerprint{};
};
template<class Hash> bool decode(const nand::Page& page, const Mac& mac, Record& out, Hash hash)
{
    const auto get = [&](size_t at,size_t n){return nand::get(page,at,n);};
    if (get(0,4)!=0x31444347 || get(4,2)!=1 || get(6,2)!=80 || get(2044,4)!=nand::crc(page,2044))
        return false;
    const auto sequence=get(8,8);
    const auto phase=page[16];
    if (!sequence || sequence>UINT32_MAX || phase<1 || phase>8) return false;
    for (size_t i=17;i<24;++i) if (page[i]) return false;
    for (size_t i=74;i<80;++i) if (page[i]) return false;
    const auto* p=page.data()+80;
    const auto* m=p+48;
    const auto* b=m+16;
    const auto frames=p[12];
    const size_t size=336+size_t(frames)*256;
    if (get(72,2)!=size || frames>2 || bytes::get(p,4)!=0x31454342 ||
        bytes::get(p+4,2)!=1 || bytes::get(p+6,2)!=48 || bytes::get(p+8,2)!=288 ||
        bytes::get(p+10,2)!=256 || p[13] || p[14] || p[15] ||
        bytes::get(m,4)!=0x314d4347 || bytes::get(m+4,2)!=1 || bytes::get(m+6,2)!=288 ||
        bytes::get(m+8,2)!=1 || m[10]!=phase || m[11]>7 || bytes::get(m+12,4)!=sequence ||
        std::memcmp(b,mac.data(),mac.size()) || bytes::get(b+6,2)!=0x0220 ||
        bytes::get(b+8,2)!=3 || b[10]!=4 || (b[11]!=1 && b[11]!=2) ||
        bytes::get(b+12,4)!=0x70a767be || bytes::get(b+16,4)!=0x91336fc0 ||
        std::memcmp(b+32,page.data()+24,16)) return false;
    for (size_t i=80+size;i<2044;++i) if (page[i]) return false;
    bool nonce=false;
    for (size_t i=24;i<40;++i) nonce|=page[i]!=0;
    const auto generation=bytes::get(b+20,4), epoch=bytes::get(b+24,8);
    if (!nonce || !generation || !epoch || generation>UINT32_MAX-4 || epoch>UINT64_MAX-4) return false;
    std::array<uint8_t,188> encoded{};
    bytes::put(encoded.data(),0x31424347,4);
    bytes::put(encoded.data()+4,1,2);
    bytes::put(encoded.data()+6,encoded.size(),2);
    std::memcpy(encoded.data()+8,b,180);
    Digest digest{};
    if (!hash(encoded.data(),encoded.size(),digest) || std::memcmp(digest.data(),page.data()+40,32) ||
        !hash(page.data(),page.size(),out.fingerprint)) return false;
    out.binding=b;out.generation=uint32_t(generation);out.epoch=epoch;
    out.sequence=uint32_t(sequence);out.phase=phase;
    return true;
}
constexpr bool follows(uint8_t before,uint8_t after)
{
    if (after==8) return before<7;
    if (before==1) return after==2 || after==6;
    if (before==2) return after==3 || after==5 || after==6;
    if (before==3) return after==4 || after==5;
    if (before==4 || before==5) return after==6;
    return before==6 && after==7;
}
template<class Hash> Status load(const Pages& pages, const Mac& mac, Record& selected, Hash hash)
{
    bool marked=false;
    for (unsigned i=0;i<2;++i) {
        if (nand::validMarker(pages[i])) marked=true;
        else if (!nand::blank(pages[i])) return Status::Blocked;
    }
    Record pair[2]{};
    unsigned count=0;
    for (unsigned i=2;i<4;++i) {
        if (nand::blank(pages[i])) continue;
        if (!marked || !decode(pages[i],mac,pair[count],hash)) return Status::Blocked;
        ++count;
    }
    if (!count) return Status::Missing;
    if (count==1) {
        if (pair[0].phase!=1 || pair[0].sequence!=1) return Status::Blocked;
        selected=pair[0];
    } else {
        const unsigned n=pair[0].sequence>pair[1].sequence?0:1;
        const auto& a=pair[1-n];const auto& b=pair[n];
        if (uint64_t(a.sequence)+1!=b.sequence || !follows(a.phase,b.phase) ||
            std::memcmp(a.binding,b.binding,180) || (a.sequence==1 && a.phase!=1)) return Status::Blocked;
        selected=b;
    }
    return Status::Paired;
}
template<class Hash> bool matchesSource(const Record& c,const mosaico_gauge_contrast::Record& g,Hash hash)
{
    if (g.arm!=mosaico_gauge_contrast::Arm::C || g.generation<c.generation ||
        g.epoch<c.epoch || g.generation-c.generation!=g.epoch-c.epoch ||
        g.generation-c.generation>4) return false;
    constexpr char domain[]="MOSAICO-GAUGE-COLD-SOURCE-v1\n";
    std::array<uint8_t,sizeof(domain)-1+23+222> input{};
    auto* p=input.data()+sizeof(domain)-1;
    std::memcpy(input.data(),domain,sizeof(domain)-1);
    std::memcpy(p,c.binding,11); // Physical MAC and gauge identity.
    std::memcpy(p+11,c.binding+20,12); // Original GCT1 generation and epoch.
    std::memcpy(p+23,g.source.data(),g.source.size());
    Digest digest{};
    return hash(input.data(),input.size(),digest) &&
           std::memcmp(digest.data(),c.binding+144,digest.size())==0;
}
}

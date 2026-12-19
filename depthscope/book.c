/* Prices and quantities use 10^-8 units. Band comparisons are exact. */
#include <math.h>
#include <stdbool.h>
#include <stdint.h>
#include <stdlib.h>
#include <string.h>
#include <zlib.h>

#define SCALE 100000000.0L

typedef struct {
    int64_t price, quantity;
    char checksum_digits[42];
} Level;

typedef struct {
    Level *levels;
    size_t count, capacity;
    bool truncated;
} Side;

typedef struct {
    Side sides[2]; /* asks, bids */
    size_t depth; /* zero for the full Coinbase book */
    bool initialized;
} Book;

typedef struct {
    double mid, spread, buy_usd, sell_usd;
    bool buy_covered, sell_covered;
} Metrics;

Book *book_create(size_t depth) {
    Book *book = calloc(1, sizeof(*book));
    if (book) book->depth = depth;
    return book;
}

void book_destroy(Book *book) {
    if (!book) return;
    free(book->sides[0].levels);
    free(book->sides[1].levels);
    free(book);
}

void book_reset(Book *book, bool initialized) {
    for (size_t i = 0; i < 2; ++i) {
        book->sides[i].count = 0;
        book->sides[i].truncated = false;
    }
    book->initialized = initialized;
}

bool book_set(Book *book, bool bid, int64_t price, int64_t quantity, const char *digits) {
    if (!book->initialized || price <= 0 || quantity < 0) return false;
    Side *side = &book->sides[bid];
    size_t left = 0, right = side->count;
    while (left < right) {
        size_t middle = left + (right - left) / 2;
        int64_t other = side->levels[middle].price;
        if (bid ? other > price : other < price) left = middle + 1;
        else right = middle;
    }
    Level *levels = side->levels;
    bool exists = left < side->count && levels[left].price == price;
    if (quantity == 0) {
        if (exists) {
            memmove(levels + left, levels + left + 1, (--side->count - left) * sizeof(*levels));
        }
        return true;
    }

    size_t digit_count = strlen(digits);
    if (digit_count >= sizeof(levels[0].checksum_digits)) return false;
    if (!exists) {
        if (side->count == side->capacity) {
            size_t capacity = side->capacity ? side->capacity * 2 : 128;
            levels = realloc(levels, capacity * sizeof(*levels));
            if (!levels) return false;
            side->levels = levels;
            side->capacity = capacity;
        }
        memmove(levels + left + 1, levels + left, (side->count++ - left) * sizeof(*levels));
    }
    levels[left].price = price;
    levels[left].quantity = quantity;
    memcpy(levels[left].checksum_digits, digits, digit_count + 1);
    return true;
}

uint32_t book_finish(Book *book) {
    uLong checksum = crc32(0, Z_NULL, 0);
    if (!book->depth) return 0;
    for (size_t i = 0; i < 2; ++i) {
        Side *side = &book->sides[i];
        if (side->count >= book->depth) {
            side->count = book->depth;
            side->truncated = true;
        }
        for (size_t j = 0; j < side->count && j < 10; ++j) {
            const char *digits = side->levels[j].checksum_digits;
            checksum = crc32(checksum, (const Bytef *) digits, (uInt) strlen(digits));
        }
    }
    return (uint32_t) checksum;
}

static bool in_band(int64_t price, __int128 boundary, bool bid) {
    __int128 scaled = (__int128) price * 2000;
    return bid ? scaled >= boundary : scaled <= boundary;
}

static double liquidity(const Side *side, __int128 boundary, bool bid) {
    long double total = 0;
    for (size_t i = 0; i < side->count; ++i) {
        const Level *level = &side->levels[i];
        if (!in_band(level->price, boundary, bid)) break;
        total += (long double) level->price * level->quantity;
    }
    return (double) (total / (SCALE * SCALE));
}

bool book_metrics(const Book *book, Metrics *out) {
    const Side *asks = &book->sides[0], *bids = &book->sides[1];
    if (!book->initialized || !asks->count || !bids->count) return false;
    int64_t ask = asks->levels[0].price, bid = bids->levels[0].price;
    if (ask <= bid) return false;

    __int128 midpoint_twice = (__int128) ask + bid;
    __int128 upper = midpoint_twice * 1001, lower = midpoint_twice * 999;
    out->mid = (double) (midpoint_twice / (2 * SCALE));
    out->spread = (double) ((ask - bid) / SCALE);
    /* Equality suffices because unseen levels are strictly worse. */
    out->buy_covered = !asks->truncated || (__int128) asks->levels[asks->count - 1].price * 2000 >= upper;
    out->sell_covered = !bids->truncated || (__int128) bids->levels[bids->count - 1].price * 2000 <= lower;
    out->buy_usd = out->buy_covered ? liquidity(asks, upper, false) : 0;
    out->sell_usd = out->sell_covered ? liquidity(bids, lower, true) : 0;
    return true;
}

size_t book_levels(const Book *book, bool bid, const Level **levels) {
    *levels = book->sides[bid].levels;
    return book->sides[bid].count;
}

void book_mark_truncated(Book *book, bool bid, bool truncated) {
    book->sides[bid].truncated = truncated;
}

bool book_truncated(const Book *book, bool bid) {
    return book->sides[bid].truncated;
}

#define WINDOW 60

typedef struct {
    double mid, spread, trade_usd, trade_flow_usd;
    bool unknown_trade_side;
    double buy, sell;
    size_t updates;
} Sample;

typedef struct {
    Sample samples[WINDOW];
    size_t next, count;
    double trade_usd, trade_flow_usd;
    bool unknown_trade_side;
    size_t updates, depth_count;
} Rolling;

typedef struct {
    double buy, sell, imbalance, spread_bps, spread_30s_bps, trade_usd_60s, volatility_60s_bps;
    double trade_flow_usd_60s;
    bool trade_flow_known;
    double buy_change_5s, sell_change_5s, buy_change_15s, sell_change_15s, buy_change_60s, sell_change_60s;
    double buy_volatility_60s, sell_volatility_60s, book_updates_5s, book_updates_60s;
    double return_5s_bps, return_60s_bps;
    bool history_ready;
} Features;

void rolling_trade(Rolling *state, double usd, int taker_sign) {
    state->trade_usd += usd;
    state->trade_flow_usd += taker_sign * usd;
    if (taker_sign == 0 && usd > 0) state->unknown_trade_side = true;
}

bool rolling_update(Rolling *state, const Metrics *metrics, Features *out) {
    if (!metrics || !metrics->buy_covered || !metrics->sell_covered) {
        memset(state, 0, sizeof(*state));
        return false;
    }

    // The slot about to be overwritten holds the exact 60-second lag.
    Sample lag60 = state->samples[state->next];
    bool history_ready = state->depth_count == WINDOW;
    if (!history_ready) ++state->depth_count;
    double buy = metrics->buy_usd, sell = metrics->sell_usd;
    Sample latest = {
        metrics->mid, metrics->spread, state->trade_usd, state->trade_flow_usd, state->unknown_trade_side,
        log1p(buy), log1p(sell), state->updates
    };
    state->samples[state->next] = latest;
    state->updates = 0;
    state->trade_usd = 0;
    state->trade_flow_usd = 0;
    state->unknown_trade_side = false;
    state->next = (state->next + 1) % WINDOW;
    if (state->count < WINDOW) ++state->count;
    if (state->count < WINDOW) return false;

    double spread = 0, trade = 0, trade_flow = 0, mean = 0, sum_squares = 0;
    double buy_mean = 0, sell_mean = 0, buy_m2 = 0, sell_m2 = 0;
    size_t updates = 0, recent_updates = 0;
    bool trade_flow_known = true;
    for (size_t i = 0; i < WINDOW; ++i) {
        size_t index = (state->next + i) % WINDOW;
        Sample current = state->samples[index];
        double db = current.buy - buy_mean, ds = current.sell - sell_mean;
        buy_mean += db / (i + 1);
        sell_mean += ds / (i + 1);
        buy_m2 += db * (current.buy - buy_mean);
        sell_m2 += ds * (current.sell - sell_mean);
        updates += current.updates;
        if (i >= WINDOW - 5) recent_updates += current.updates;
        trade += current.trade_usd;
        trade_flow += current.trade_flow_usd;
        trade_flow_known = trade_flow_known && !current.unknown_trade_side;
        if (i >= WINDOW - 30) spread += current.spread / current.mid;
        if (i > 0) {
            Sample prior = state->samples[(index + WINDOW - 1) % WINDOW];
            double result = log(current.mid / prior.mid);
            double delta = result - mean;
            mean += delta / i;
            sum_squares += delta * (result - mean);
        }
    }

    *out = (Features) {
        .buy = latest.buy,
        .sell = latest.sell,
        .imbalance = buy + sell > 0 ? (buy - sell) / (buy + sell) : 0,
        .spread_bps = metrics->spread / metrics->mid * 10000,
        .spread_30s_bps = spread / 30 * 10000,
        .trade_usd_60s = log1p(trade),
        .volatility_60s_bps = sqrt(sum_squares / (WINDOW - 1)) * 10000,
        .trade_flow_usd_60s = copysign(log1p(fabs(trade_flow)), trade_flow),
        .trade_flow_known = trade_flow_known,
        .history_ready = history_ready
    };
    if (history_ready) {
        Sample lag5 = state->samples[(state->next + WINDOW - 6) % WINDOW];
        Sample lag15 = state->samples[(state->next + WINDOW - 16) % WINDOW];
        out->buy_change_5s = latest.buy - lag5.buy;
        out->sell_change_5s = latest.sell - lag5.sell;
        out->buy_change_15s = latest.buy - lag15.buy;
        out->sell_change_15s = latest.sell - lag15.sell;
        out->buy_change_60s = latest.buy - lag60.buy;
        out->sell_change_60s = latest.sell - lag60.sell;
        out->buy_volatility_60s = sqrt(buy_m2 / WINDOW);
        out->sell_volatility_60s = sqrt(sell_m2 / WINDOW);
        out->book_updates_5s = log1p(recent_updates);
        out->book_updates_60s = log1p(updates);
        out->return_5s_bps = log(latest.mid / lag5.mid) * 10000;
        out->return_60s_bps = log(latest.mid / lag60.mid) * 10000;
    }
    return true;
}

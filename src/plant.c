#include "plant.h"

#include <math.h>
#include <stdio.h>
#include <string.h>

#define F 96485.33212
#define R 8.31446262
#define T_REF 1073.15
#define ATM 1.01325

static double clamp(double v, double lo, double hi) { return v < lo ? lo : v > hi ? hi : v; }

/* Standard potentials: Meyen (2017) eq. 3.16 and eq. 4.5. Standard pressure is
 * treated as 1 atm, the basis those fits were used on. */
static double e0_co2(double t) { return 1.4629 - 4.4924e-4 * t; }
static double e0_carbon(double t) { return (1.118e5 + 88.5 * t) / (2 * F); }

double nernst_co2(double x, double p_o2, double t) {
    x = clamp(x, 1e-9, 1 - 1e-9);
    return e0_co2(t) + R * t / (2 * F) * (log(x / (1 - x)) + 0.5 * log(p_o2 / ATM));
}

static double xlogx(double x) { return x > 0 ? x * log(x) : 0; }

/* Average of nernst_co2 over a channel in which x rises linearly (Meyen 3.18). */
double nernst_co2_mean(double x0, double x1, double p_o2, double t) {
    if (fabs(x1 - x0) < 1e-6) return nernst_co2(0.5 * (x0 + x1), p_o2, t);
    double g1 = xlogx(x1) + xlogx(1 - x1), g0 = xlogx(x0) + xlogx(1 - x0);
    return e0_co2(t) + R * t / (2 * F) * ((g1 - g0) / (x1 - x0) + 0.5 * log(p_o2 / ATM));
}

double nernst_carbon(double p_co, double p_o2, double t) {
    return e0_carbon(t) + R * t / (2 * F) * (0.5 * log(p_o2 / ATM) - log(fmax(p_co, 1e-12) / ATM));
}

/* Ni + CO2 = NiO + CO. Oxygen potential of Ni + NiO: -470768 + 171.77 T J/mol O2
 * (OSTI 7199349, 800-1300 K). */
double ni_oxidation_x(double t) {
    double dmu = (-470768 + 171.77 * t) + 4 * F * e0_co2(t); /* J per mol O2 */
    return 1 / (1 + exp(dmu / (2 * R * t)));
}

/* Thermal network. Masses and heat capacities are from Meyen table 15; heat
 * leaks from p. 155. The cell-to-cell conductance is set so that the side leak
 * gives the 5 C steady-state spread reported there. */
#define C_CELL (50 * 0.620 + 8 * 0.600)                        /* J/K */
#define C_END (56.5 * 0.4608 + 155 * 0.68079 + 100 * 0.620)    /* J/K */
#define G_CELL 4.85                                            /* W/K */
#define LEAK_SPAN 775.0                                        /* K */
static const double LEAK_W[3] = {42.6, 20.5, 19.4};            /* top, bottom, side */
#define PREHEAT_W 22.4                                         /* at 55 g/h */
#define TAU_FLOW 3.0     /* s, compressor; assumed */
#define TAU_DENSITY 5.0  /* s, inlet disturbance; assumed */
#define TAU_PRESSURE 60  /* s, change of ambient pressure; faster than a real descent */
#define TAU_RECIRC 3.0   /* s at 55 g/h; assumed */
#define TAU_SENSOR 3.0   /* s, exhaust CO sensor; assumed */
#define HOLDUP 1.8e-5    /* mol of carbon gas per cell, 0.5 s at 55 g/h; assumed */
#define STILL 2.75       /* g/h; far below this the gas in a channel is uniform. Assumed */
#define SLEW 5.0         /* V/s or A/s, supply; assumed */
#define V_MAX 16.0       /* V, supply compliance in current mode; assumed */
/* Voltage climb at the coking limit was about 4e-5 V/s near 0.15 A/cm2 and 0.1 V
 * over the carbon potential (Meyen table 8). Linear in the excess: assumed. */
#define CARBON_RATE 2.7e-3 /* ohm cm2 per V per s */
#define HOT 873.15         /* K, below this nickel oxidation is not scored; assumed */

void plant_init(plant_t *p) {
    memset(p, 0, sizeof *p);
    p->asr_ref = 0.9922;
    p->ea = 82557;
    p->v_act = 0.0216;
    p->area = 22.74;
    p->r_lead = 0.15;
    p->recirc = 0.06;
    p->y_carbon = 0.951 + 5.8e-4;
    p->molar_mass = 43.4;
    p->x_fresh = 5.8e-4 / 0.951;
    p->p_cath_ref = 0.56;
    p->p_cath_exp = 1;
    p->p_anode = 0.5;
    p->i_limit = 4;
    p->t_base = 298.15;
    p->density = p->density_lag = p->heater_gain = p->asr_gain = 1;
    p->pressure_gain = p->pressure_lag = 1;
    p->x_in = p->x_sensor = p->x_fresh;
    p->excess = p->excess_max = -10; /* no current yet */
    for (int k = 0; k < NCELL; k++) {
        p->asr_cell[k] = p->flow_cell[k] = 1;
        p->x_out[k] = p->x_fresh;
    }
    for (int k = 0; k < NNODE; k++) p->temp[k] = p->t_base;
}

static void heat_step(plant_t *p, double dt, const double *q_cell) {
    double *T = p->temp, dT[NNODE], g = 1 / LEAK_SPAN;
    for (int k = 0; k < NNODE; k++) {
        double q = 0;
        if (k > 0) q += G_CELL * (T[k - 1] - T[k]);
        if (k < NNODE - 1) q += G_CELL * (T[k + 1] - T[k]);
        if (k == 0 || k == NNODE - 1) {
            int end = k != 0;
            q += clamp(p->heat_cmd[end], 0, 87.5) * p->heater_gain;
            q -= LEAK_W[end] * g * (T[k] - p->t_base);
            if (!end) q -= PREHEAT_W * g * (T[k] - p->t_base) * p->flow / 55;
            dT[k] = q * dt / C_END;
        } else {
            q -= LEAK_W[2] / NCELL * g * (T[k] - p->t_base);
            dT[k] = (q + q_cell[k - 1]) * dt / C_CELL;
        }
    }
    for (int k = 0; k < NNODE; k++) T[k] += dT[k];
}

/* Start at the steady profile that holds the mean cell temperature at kelvin. */
void plant_make_hot(plant_t *p, double kelvin) {
    double zero[NCELL] = {0};
    for (int k = 0; k < NNODE; k++) p->temp[k] = kelvin;
    for (int n = 0; n < 40000; n++) {
        double mean = 0;
        for (int k = 1; k <= NCELL; k++) mean += p->temp[k] / NCELL;
        for (int e = 0; e < 2; e++)
            p->heat_cmd[e] = clamp(LEAK_W[e] + LEAK_W[2] / 2 + 5 * (kelvin - mean), 0, 87.5);
        heat_step(p, 0.5, zero);
    }
}

double plant_cathode_pressure(const plant_t *p) {
    if (p->p_cath_exp == 0) return p->p_cath_ref * p->pressure_lag;
    return fmax(p->p_cath_ref * p->pressure_lag * pow(fmax(p->flow, 0) / 55, p->p_cath_exp), 0.01);
}

double plant_coldest(const plant_t *p) {
    double t = p->temp[1];
    for (int k = 2; k <= NCELL; k++) t = fmin(t, p->temp[k]);
    return t;
}

void plant_step(plant_t *p) {
    const double dt = PLANT_DT;
    double dv = clamp(p->v_cmd - p->v, -SLEW * dt, SLEW * dt);
    p->v = fmax(p->v + dv, 0);
    p->i_set = fmax(p->i_set + clamp(p->i_cmd - p->i_set, -SLEW * dt, SLEW * dt), 0);
    p->density_lag += (p->density - p->density_lag) * dt / TAU_DENSITY;
    p->pressure_lag += (p->pressure_gain - p->pressure_lag) * dt / TAU_PRESSURE;
    p->flow += (fmax(p->flow_cmd, 0) * p->density_lag - p->flow) * dt / TAU_FLOW;

    const double p_anode = p->p_anode * p->pressure_lag;

    /* electrical: series string, voltage source, no reverse current */
    double e[NCELL], r[NCELL], e_sum = 0, r_sum = p->r_lead;
    double v_act = p->v_act * (1 - exp(-p->i / 0.1));
    /* With gas flowing, composition rises linearly from inlet to outlet. With no
     * flow the whole channel reacts until it is uniform. */
    double still = exp(-p->flow / STILL);
    for (int k = 0; k < NCELL; k++) {
        double t = p->temp[k + 1], x0 = p->x_in + (p->x_out[k] - p->x_in) * still;
        e[k] = nernst_co2_mean(x0, p->x_out[k], p_anode, t) + v_act;
        r[k] = (p->asr_ref * p->asr_cell[k] * p->asr_gain * exp(p->ea / R * (1 / t - 1 / T_REF)) +
                p->carbon[k]) / p->area;
        e_sum += e[k];
        r_sum += r[k];
    }
    if (p->supply_cc != 0)
        p->i = clamp(fmin(p->i_set, (V_MAX - e_sum) / r_sum), 0, p->i_limit);
    else
        p->i = clamp((p->v - e_sum) / r_sum, 0, p->i_limit);

    /* gas: moles of CO + CO2 per cell are conserved along the channel */
    double fresh = p->flow / 3600 / p->molar_mass * p->y_carbon;
    double per_cell = fresh / (1 - p->recirc) / NCELL;
    double mean = 0, pc = plant_cathode_pressure(p), q_cell[NCELL];
    double excess = -10;
    double v_tn;
    for (int k = 0; k < NCELL; k++) {
        double n = per_cell * p->flow_cell[k], t = p->temp[k + 1];
        double dx = (n * (p->x_in - p->x_out[k]) + p->i / (2 * F)) / HOLDUP * dt;
        p->x_out[k] = clamp(p->x_out[k] + dx, 1e-6, 0.9999);
        mean += p->x_out[k] / NCELL;
        p->v_cell[k] = e[k] + p->i * r[k];
        p->e_coke[k] = nernst_carbon(p->x_out[k] * p->y_carbon * pc, p_anode, t);
        /* Carbon can form electrochemically when the cell voltage passes the
         * carbon potential, or from the gas alone beyond the Boudouard point,
         * where the CO2 potential at the outlet passes it too. */
        double over = nernst_co2(p->x_out[k], p_anode, t) - p->e_coke[k];
        if (p->i > 1e-3) over = fmax(over, p->v_cell[k] - p->e_coke[k]);
        excess = fmax(excess, over);
        if (over > 0) p->carbon[k] += CARBON_RATE * over * dt;
        v_tn = -8.655e-9 * t * t - 1.496e-6 * t + 1.475; /* Meyen eq. 3.11 */
        q_cell[k] = p->i * (p->v_cell[k] - v_tn);
    }
    double rel = fmin(p->flow / 55, 1);
    p->x_in += ((1 - p->recirc) * p->x_fresh + p->recirc * mean - p->x_in) * rel * dt / TAU_RECIRC;
    p->x_sensor += (mean - p->x_sensor) * dt / TAU_SENSOR;
    heat_step(p, dt, q_cell);

    /* scoring */
    p->excess = excess;
    p->excess_max = fmax(p->excess_max, excess);
    if (excess > 0) p->t_coke += dt;
    double hot = 0;
    for (int k = 1; k <= NCELL; k++) hot = fmax(hot, p->temp[k]);
    p->x_ox = ni_oxidation_x(hot);
    if (p->flow > 2 && hot > HOT && p->x_in < p->x_ox) p->t_ox += dt;
    p->o2_g += p->i * NCELL * 31.998 / (4 * F) * dt;
    p->t += dt;
}

double *plant_param(plant_t *p, const char *name) {
    static const char *names[] = {"asr_ref", "ea", "v_act", "area", "r_lead", "recirc", "y_carbon",
                                  "molar_mass", "x_fresh", "p_cath_ref", "p_cath_exp", "p_anode",
                                  "i_limit", "t_base", "supply_cc"};
    double *fields[] = {&p->asr_ref, &p->ea, &p->v_act, &p->area, &p->r_lead, &p->recirc, &p->y_carbon,
                        &p->molar_mass, &p->x_fresh, &p->p_cath_ref, &p->p_cath_exp, &p->p_anode,
                        &p->i_limit, &p->t_base, &p->supply_cc};
    for (unsigned k = 0; k < sizeof names / sizeof *names; k++)
        if (!strcmp(name, names[k])) return fields[k];
    int cell, used = 0;
    if (sscanf(name, "asr_cell_%d%n", &cell, &used) == 1 && !name[used] && cell >= 0 && cell < NCELL)
        return &p->asr_cell[cell];
    used = 0;
    if (sscanf(name, "flow_cell_%d%n", &cell, &used) == 1 && !name[used] && cell >= 0 && cell < NCELL)
        return &p->flow_cell[cell];
    return 0;
}

int plant_observe(const plant_t *p, const char *name, double *out) {
    const char *names[] = {"time", "current", "supply_v", "flow", "x_in", "x_ox", "x_out_mean", "t_cold",
                           "t_top", "t_bottom", "excess", "excess_max", "t_coke", "t_ox", "o2_g", "p_cath",
                           "v_cell_max", "carbon_max", "heat_top", "heat_bottom"};
    double x = 0, vmax = 0, cmax = 0;
    for (int k = 0; k < NCELL; k++) {
        x += p->x_out[k] / NCELL;
        vmax = fmax(vmax, p->v_cell[k]);
        cmax = fmax(cmax, p->carbon[k]);
    }
    double vals[] = {p->t, p->i, p->v, p->flow, p->x_in, p->x_ox, x, plant_coldest(p), p->temp[1],
                     p->temp[NCELL], p->excess, p->excess_max, p->t_coke, p->t_ox, p->o2_g,
                     plant_cathode_pressure(p), vmax, cmax, p->heat_cmd[0], p->heat_cmd[1]};
    for (unsigned k = 0; k < sizeof names / sizeof *names; k++)
        if (!strcmp(name, names[k])) {
            *out = vals[k];
            return 0;
        }
    return -1;
}

/* Emulated solid-oxide CO2 electrolysis stack. See docs in README, "Model". */
#ifndef PLANT_H
#define PLANT_H

#define NCELL 10
#define NNODE (NCELL + 2) /* top heater end, ten cells, bottom heater end */
#define PLANT_DT 0.05

typedef struct {
    /* parameters, settable by name */
    double asr_ref;    /* ohm cm2 at 1073.15 K */
    double ea;         /* J/mol */
    double v_act;      /* V */
    double area;       /* cm2 */
    double r_lead;     /* ohm, whole loop */
    double recirc;     /* fraction of cathode exhaust returned to the inlet */
    double y_carbon;   /* mole fraction of CO2 + CO in the fresh gas */
    double molar_mass; /* g/mol of the fresh gas */
    double x_fresh;    /* CO / (CO + CO2) in the fresh gas */
    double p_cath_ref; /* bar at 55 g/h */
    double p_cath_exp; /* cathode pressure ~ flow^exp */
    double p_anode;    /* bar of O2 */
    double i_limit;    /* A, supply limit */
    double t_base;     /* K, surroundings */
    double supply_cc;  /* 0: the supply holds a voltage; 1: it holds a current */
    double asr_cell[NCELL];  /* multiplier per cell */
    double flow_cell[NCELL]; /* share of the flow, mean 1 */
    /* actuator inputs */
    double v_cmd, i_cmd, flow_cmd, heat_cmd[2];
    /* disturbances */
    double density, heater_gain, asr_gain, pressure_gain;
    /* state */
    double t, v, i_set, flow, density_lag, pressure_lag, x_in, x_out[NCELL], x_sensor, temp[NNODE], carbon[NCELL], i;
    double v_cell[NCELL], e_coke[NCELL];
    /* scoring */
    double t_coke, t_ox, excess, excess_max, o2_g, x_ox;
} plant_t;

double nernst_co2(double x, double p_o2, double temp);              /* CO2 -> CO */
double nernst_co2_mean(double x0, double x1, double p_o2, double temp);
double nernst_carbon(double p_co, double p_o2, double temp);        /* CO -> C */
double ni_oxidation_x(double temp);                                 /* CO/(CO+CO2) */

void plant_init(plant_t *p);
void plant_step(plant_t *p);
void plant_make_hot(plant_t *p, double kelvin);
double plant_cathode_pressure(const plant_t *p);
double plant_coldest(const plant_t *p);
double *plant_param(plant_t *p, const char *name); /* NULL if unknown */
int plant_observe(const plant_t *p, const char *name, double *out); /* 0 if known */

#endif

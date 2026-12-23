// SPDX-License-Identifier: GPL-2.0
// 直接读内核 IIO 缓冲区，统计两路传感器的速率、间隔和数值。
// 用法：gcc -O2 imu_stat.c -o imu_stat -lm; sudo systemctl stop aiosd; sudo ./imu_stat [秒数]
#include <dirent.h>
#include <fcntl.h>
#include <math.h>
#include <poll.h>
#include <stdint.h>
#include <stdio.h>
#include <stdlib.h>
#include <string.h>
#include <time.h>
#include <unistd.h>

struct frame { int16_t v[3]; int16_t pad; int64_t ts; };
struct dev {
	const char *name, *chan;
	char dir[300];
	int fd;
	double scale, gap_max, sum[3], sum2[3], norm, was_on;
	int64_t first, last;
	long n, late, back, dup;
	int16_t prev[3];
};

static int put(struct dev *d, const char *file, const char *val)
{
	char p[400];
	snprintf(p, sizeof(p), "%s/%s", d->dir, file);
	int fd = open(p, O_WRONLY), ok = fd >= 0 && write(fd, val, strlen(val)) > 0;
	if (!ok) perror(p);
	if (fd >= 0) close(fd);
	return ok;
}
static double num(struct dev *d, const char *file)
{
	char p[400]; double v = 0;
	snprintf(p, sizeof(p), "%s/%s", d->dir, file);
	FILE *f = fopen(p, "r");
	if (f) { if (fscanf(f, "%lf", &v) != 1) v = 0; fclose(f); }
	return v;
}
static int find(struct dev *d)
{
	const char *base = "/sys/bus/iio/devices";
	DIR *dir = opendir(base);
	struct dirent *e;
	while (dir && (e = readdir(dir))) {
		char p[400], name[64] = "";
		snprintf(p, sizeof(p), "%s/%s/name", base, e->d_name);
		FILE *f = fopen(p, "r");
		if (!f) continue;
		if (fscanf(f, "%63s", name) != 1) name[0] = 0;
		fclose(f);
		if (strcmp(name, d->name)) continue;
		snprintf(d->dir, sizeof(d->dir), "%s/%s", base, e->d_name);
		snprintf(p, sizeof(p), "/dev/%s", e->d_name);
		d->was_on = num(d, "buffer/enable");
		put(d, "buffer/enable", "0");
		for (int i = 0; i < 3; i++) {
			snprintf(p + 200, 100, "scan_elements/in_%s_%c_en", d->chan, 'x' + i);
			put(d, p + 200, "1");
		}
		put(d, "scan_elements/in_timestamp_en", "1");
		put(d, "buffer/length", "512");
		snprintf(p + 200, 100, "in_%s_scale", d->chan);
		d->scale = num(d, p + 200);
		put(d, "buffer/enable", "1");
		d->fd = open(p, O_RDONLY | O_NONBLOCK);
		closedir(dir);
		return d->fd >= 0;
	}
	fprintf(stderr, "%s not found\n", d->name);
	return 0;
}
int main(int argc, char **argv)
{
	struct dev d[2] = {{.name = "bmi088-accel", .chan = "accel"}, {.name = "bmi088-gyro", .chan = "anglvel"}};
	double secs = argc > 1 ? atof(argv[1]) : 5;
	if (!find(&d[0]) || !find(&d[1])) return 1;
	double rec = num(&d[0], "csb1_recoveries"), lost = num(&d[1], "samples_lost");
	struct timespec t0, t;
	clock_gettime(CLOCK_MONOTONIC, &t0);
	do {
		struct pollfd p[2] = {{d[0].fd, POLLIN, 0}, {d[1].fd, POLLIN, 0}};
		poll(p, 2, 200);
		for (int k = 0; k < 2; k++) {
			struct frame f[64];
			ssize_t got = read(d[k].fd, f, sizeof(f));
			for (int i = 0; i < got / (ssize_t)sizeof(f[0]); i++) {
				struct dev *x = &d[k];
				double gap = x->n ? (f[i].ts - x->last) / 1e6 : 2.5, s = 0;
				if (!x->n) x->first = f[i].ts;
				if (gap <= 0) x->back++;
				if (gap > 3.75) x->late++;
				if (gap > x->gap_max) x->gap_max = gap;
				if (x->n && !memcmp(x->prev, f[i].v, 6)) x->dup++;
				memcpy(x->prev, f[i].v, 6);
				x->last = f[i].ts;
				for (int j = 0; j < 3; j++) {
					double v = f[i].v[j] * x->scale;
					x->sum[j] += v; x->sum2[j] += v * v; s += v * v;
				}
				x->norm += sqrt(s);
				x->n++;
			}
		}
		clock_gettime(CLOCK_MONOTONIC, &t);
	} while (t.tv_sec - t0.tv_sec + (t.tv_nsec - t0.tv_nsec) / 1e9 < secs);
	for (int k = 0; k < 2; k++) {
		struct dev *x = &d[k];
		double s = (x->last - x->first) / 1e9;
		if (!x->was_on) put(x, "buffer/enable", "0");
		printf("%-13s %6ld frames %6.1f Hz  max gap %6.1f ms  gaps over 1.5 periods %ld  time went back %ld  duplicates %ld\n",
		       x->name, x->n, s > 0 ? (x->n - 1) / s : 0, x->gap_max, x->late, x->back, x->dup);
		printf("   mean");
		for (int j = 0; j < 3 && x->n; j++) printf(" %8.4f", x->sum[j] / x->n);
		printf("   std");
		for (int j = 0; j < 3 && x->n; j++)
			printf(" %7.4f", sqrt(fmax(0, x->sum2[j] / x->n - pow(x->sum[j] / x->n, 2))));
		printf("   norm %.4f\n", x->n ? x->norm / x->n : 0);
	}
	printf("accelerometer pulled back to I2C: %.0f times; gyroscope frames lost: %.0f\n", num(&d[0], "csb1_recoveries") - rec, num(&d[1], "samples_lost") - lost);
	return 0;
}

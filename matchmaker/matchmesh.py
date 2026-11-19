'''
Align two meshes
Roberto Toro, 2019
Thanks to Joan Glaunès for implementing the stereographic projection which makes the code massively faster!

Matchmesh 4 replaces the finite-difference gradient (fmin_l_bfgs_b(..., approx_grad=True))
with the closed-form analytic gradient derived in docs/3.closed-form-differentiation.md.
The forward pipeline (sphere/project/energy) is unchanged from matchmesh2.py; energy_grad()
below is the only functional addition, plus the corresponding change in minimisation().
'''

import sys
import os
import igl
import numpy as np
from scipy.sparse import csc_matrix
from scipy.sparse.linalg import eigsh
import scipy
from scipy.optimize import fmin_l_bfgs_b
import time
import subprocess as sp

# global variables
it = None
k = None
L = None
evecs = None
Smov = None
Sref = None
Fmov = None
Vref = None
Fref = None
Ux = None
Uy = None
Uz = None
UxLUx = None
UyLUy = None
UzLUz = None
_last_E = None # cached energy value, set by energy_grad() and reused by iteration() for logging

# global variables for the two reference grids (one per pole) in stereographic coordinates
Ng = 201 # grid size
Sg = 1.01  # range of stereographic coordinates u, v : [-Sg, Sg] (must be slightly >1 to cover all sphere)
hg = 2*Sg/(Ng-1) # grid spacing
xg_nat1, yg_nat1, zg_nat1 = None, None, None # projections of grid points onto the reference mesh in native space
xg_nat2, yg_nat2, zg_nat2 = None, None, None # same for second grid

def rownormalize(v):
    norm = np.sqrt(np.sum(v**2,axis=1))
    return v/norm[:,None]

def sphere(coords, alpha=1):
    '''
    Convert eigenvector coordinates back into a sphere
    coords: weights of the linear combination of eigenvectors
    alpha: fraction of the total displacement that is actually applied
    '''
    global evecs, k, Smov

    a = coords[0:k]
    b = coords[k:2*k]
    c = coords[2*k:3*k]
    delt = np.concatenate(([evecs.dot(a)], [evecs.dot(b)], [evecs.dot(c)])).T
    sph = Smov + alpha*delt
    sph = rownormalize(sph)

    return sph

def sphere_fwd(coords, alpha=1):
    '''Forward pass of sphere(), caching the intermediates needed by sphere_bwd'''
    global evecs, k, Smov

    a = coords[0:k]
    b = coords[k:2*k]
    c = coords[2*k:3*k]
    delt = np.stack([evecs.dot(a), evecs.dot(b), evecs.dot(c)], axis=1)
    pre = Smov + alpha*delt
    nrm = np.linalg.norm(pre, axis=1)
    sph = pre / nrm[:, None]

    return sph, pre, nrm

def sphere_bwd(g_sph, pre, nrm, alpha=1):
    '''
    Backprop g_sph = dE/dsph (n,3) through the renormalization and the
    eigenvector combination, returning dE/dcoords (3k,)
    '''
    global evecs

    sph = pre / nrm[:, None]
    # tangent-plane projector (I - sph sph^T)/nrm applied to g_sph, per vertex
    radial = np.sum(sph * g_sph, axis=1)
    g_pre = (g_sph - sph * radial[:, None]) / nrm[:, None]
    g_delta = alpha * g_pre

    da = evecs.T.dot(g_delta[:, 0])
    db = evecs.T.dot(g_delta[:, 1])
    dc = evecs.T.dot(g_delta[:, 2])

    return np.concatenate((da, db, dc))

def smooth_energy(smov):
    global L
    LX=L.dot(smov[:,0])
    LY=L.dot(smov[:,1])
    LZ=L.dot(smov[:,2])
    E = LX.T.dot(LX) + LY.T.dot(LY) + LZ.T.dot(LZ)

    return E

def smooth_energy_grad(sph):
    global L
    LX, LY, LZ = L.dot(sph[:, 0]), L.dot(sph[:, 1]), L.dot(sph[:, 2])
    E = LX.dot(LX) + LY.dot(LY) + LZ.dot(LZ)
    g = 2*np.stack([L.dot(LX), L.dot(LY), L.dot(LZ)], axis=1)
    return E, g

def deformation_smooth_energy(smov):
    global L, Smov
    delt = smov - Smov
    LX=L.dot(delt[:,0])
    LY=L.dot(delt[:,1])
    LZ=L.dot(delt[:,2])
    E = LX.T.dot(LX) + LY.T.dot(LY) + LZ.T.dot(LZ)

    return E

def deformation_smooth_energy_grad(sph):
    global L, Smov
    delt = sph - Smov
    LX, LY, LZ = L.dot(delt[:, 0]), L.dot(delt[:, 1]), L.dot(delt[:, 2])
    E = LX.dot(LX) + LY.dot(LY) + LZ.dot(LZ)
    g = 2*np.stack([L.dot(LX), L.dot(LY), L.dot(LZ)], axis=1)
    return E, g

def project_tri(x,y,z):
    '''
    Project points in P=[x,y,z] into reference sphere and
    then into the native reference mesh
    '''
    global Sref, Fref, Vref

    P = np.array([x.flatten(),y.flatten(),z.flatten()]).T

    # compute closest points of P in Sref
    S, I, C, N = igl.signed_distance(P, Sref, Fref)

    # get barycentric coordinates
    F = Fref[I,:]
    Vx = Sref[F[:,0],:]
    Vy = Sref[F[:,1],:]
    Vz = Sref[F[:,2],:]
    B = igl.barycentric_coordinates(C, Vx, Vy, Vz) #_tri

    # get coordinates in Vref space
    Vx = Vref[F[:,0],:]
    Vy = Vref[F[:,1],:]
    Vz = Vref[F[:,2],:]
    V = np.zeros(P.shape)
    for i in range(len(P)):
        V[i,:] = Vx[i,:]*B[i, 0] + Vy[i,:]*B[i, 1] + Vz[i,:]*B[i, 2]

    return V[:,0].reshape(x.shape), V[:,1].reshape(x.shape), V[:,2].reshape(x.shape)

def cart2ster(x,y,z):
    '''
    Convert points on the sphere given as cartesian coordinates (x,y,z)
    to stereographic coordinates (p,u,v), where p = -sign(z) gives the pole
    of the projection and (u,v) the coordinates
    '''
    p = - np.sign(z)
    p[p==0] = 1
    tmp = 1. / (1.-p*z)
    return p, x*tmp, y*tmp

def ster2cart(p,u,v):
    '''
    Convert points on the sphere given as stereographic coordinates (p,u,v)
    to cartesian coordinates (x,y,z) ; p = -1 or 1 gives the pole of the projection
    '''
    tmp = 2. / (1. + u**2 + v**2)
    return u*tmp, v*tmp, p*(1-tmp)

def create_ref_grids():
    '''
    Create reference grids : define regular grid in stereographic (u,v) coordinates,
    then project grid points onto the reference mesh
    '''
    global xg_nat1, yg_nat1, zg_nat1, xg_nat2, yg_nat2, zg_nat2, Ng, Sg

    # regular grid in (u,v) coordinates
    tmp = np.linspace(-Sg,Sg,Ng)
    ug, vg = np.meshgrid(tmp,tmp, indexing='ij')
    # convert grid points to cartesian coordinates :
    xg, yg, zg = ster2cart(p=1,u=ug,v=vg)
    # xg, yg, zg is grid for north pole projection (p=1), xg, yg, -zg for south pole (p=-1)
    # project the two grids on native reference mesh :
    xg_nat1, yg_nat1, zg_nat1 = project_tri(xg,yg,zg)
    xg_nat2, yg_nat2, zg_nat2 = project_tri(xg,yg,-zg)

def project(smov):
    '''
    Project vertices of moving sphere into reference grid spheres and
    then project the vertices of the native moving vertices into the native
    reference mesh
    '''
    global Sref, Fref, Vref, xg_nat1, yg_nat1, zg_nat1, xg_nat2, yg_nat2, zg_nat2, Ng, hg, Sg

    V = np.zeros(smov.shape)

    # compute stereogrphic coordinates of each point in smov
    p, u, v = cart2ster(smov[:,0], smov[:,1], smov[:,2])

    # compute corresponding indices ind_u, ind_v in the reference grids
    # and "remainders" rem_u, rem_v to be used for bilinear interpolation
    def compute_indices_and_reminders(u):
        tmp = (u + Sg) / hg
        ind_u = np.floor(tmp).astype(int)
        rem_u = tmp - ind_u
        return ind_u, rem_u
    ind_u, rem_u = compute_indices_and_reminders(u)
    ind_v, rem_v = compute_indices_and_reminders(v)

    # Bilinear interpolation to find corresponding points in native reference mesh :
    def bilinear_interpolation(x, i, j, ci, cj):
        return (x[i, j]*(1-ci) + x[i+1, j]*ci)*(1-cj) + (x[i, j+1]*(1-ci) + x[i+1, j+1]*ci)*cj

    s = 1 # first compute interpolations for points such that p=1
    ind_us, ind_vs, rem_us, rem_vs = ind_u[p==s], ind_v[p==s], rem_u[p==s], rem_v[p==s]
    V[p==s,0] = bilinear_interpolation(xg_nat1, ind_us, ind_vs, rem_us, rem_vs)
    V[p==s,1] = bilinear_interpolation(yg_nat1, ind_us, ind_vs, rem_us, rem_vs)
    V[p==s,2] = bilinear_interpolation(zg_nat1, ind_us, ind_vs, rem_us, rem_vs)

    s = -1 # then for points such that p=-1
    ind_us, ind_vs, rem_us, rem_vs = ind_u[p==s], ind_v[p==s], rem_u[p==s], rem_v[p==s]
    V[p==s,0] = bilinear_interpolation(xg_nat2, ind_us, ind_vs, rem_us, rem_vs)
    V[p==s,1] = bilinear_interpolation(yg_nat2, ind_us, ind_vs, rem_us, rem_vs)
    V[p==s,2] = bilinear_interpolation(zg_nat2, ind_us, ind_vs, rem_us, rem_vs)

    return V

def project_fwd(sph):
    '''Forward pass of project(), caching the intermediates needed by project_bwd'''
    global xg_nat1, yg_nat1, zg_nat1, xg_nat2, yg_nat2, zg_nat2, hg, Sg

    x, y, z = sph[:, 0], sph[:, 1], sph[:, 2]
    p = -np.sign(z)
    p[p == 0] = 1
    t = 1. / (1. - p*z)
    u, v = x*t, y*t

    tmp_u = (u + Sg) / hg
    ind_u = np.floor(tmp_u).astype(int)
    rem_u = tmp_u - ind_u
    tmp_v = (v + Sg) / hg
    ind_v = np.floor(tmp_v).astype(int)
    rem_v = tmp_v - ind_v

    V = np.zeros_like(sph)
    grids = {1: (xg_nat1, yg_nat1, zg_nat1), -1: (xg_nat2, yg_nat2, zg_nat2)}
    for s, (gx, gy, gz) in grids.items():
        m = (p == s)
        i, j, ci, cj = ind_u[m], ind_v[m], rem_u[m], rem_v[m]
        for c, g in enumerate((gx, gy, gz)):
            V[m, c] = ((g[i, j]*(1-ci) + g[i+1, j]*ci)*(1-cj)
                     + (g[i, j+1]*(1-ci) + g[i+1, j+1]*ci)*cj)

    cache = (p, u, v, t, x, y, z, ind_u, ind_v, rem_u, rem_v)
    return V, cache

def project_bwd(g_V, cache):
    '''
    Backprop g_V = dE/dV (n,3) through the bilinear grid lookup and the
    stereographic projection, returning dE/dsph (n,3)
    '''
    global xg_nat1, yg_nat1, zg_nat1, xg_nat2, yg_nat2, zg_nat2, hg

    p, u, v, t, x, y, z, ind_u, ind_v, rem_u, rem_v = cache
    g_u = np.zeros(len(p))
    g_v = np.zeros(len(p))

    grids = {1: (xg_nat1, yg_nat1, zg_nat1), -1: (xg_nat2, yg_nat2, zg_nat2)}
    for s, (gx, gy, gz) in grids.items():
        m = (p == s)
        i, j, ci, cj = ind_u[m], ind_v[m], rem_u[m], rem_v[m]
        gu_m = np.zeros(m.sum())
        gv_m = np.zeros(m.sum())
        for c, g in enumerate((gx, gy, gz)):
            dV_dci = (1-cj)*(g[i+1, j]-g[i, j]) + cj*(g[i+1, j+1]-g[i, j+1])
            dV_dcj = (1-ci)*(g[i, j+1]-g[i, j]) + ci*(g[i+1, j+1]-g[i+1, j])
            gu_m += g_V[m, c] * dV_dci
            gv_m += g_V[m, c] * dV_dcj
        g_u[m] = gu_m / hg
        g_v[m] = gv_m / hg

    pt2 = p * t**2
    g_x = g_u * t
    g_y = g_v * t
    g_z = g_u * (x * pt2) + g_v * (y * pt2)

    return np.stack([g_x, g_y, g_z], axis=1)

def project_energy(sph):
    global L, Ux, Uy, Uz, UxLUx, UyLUy, UzLUz, Fmov

    Vmov_proj = project(sph)

    X = Vmov_proj[:,0]
    Y = Vmov_proj[:,1]
    Z = Vmov_proj[:,2]
    Ex = UxLUx + X.T.dot(L.dot(X)) - 2 * Ux.T.dot(L.dot(X))
    Ey = UyLUy + Y.T.dot(L.dot(Y)) - 2 * Uy.T.dot(L.dot(Y))
    Ez = UzLUz + Z.T.dot(L.dot(Z)) - 2 * Uz.T.dot(L.dot(Z))

    return Ex + Ey + Ez

def project_energy_grad(sph):
    global L, Ux, Uy, Uz, UxLUx, UyLUy, UzLUz

    V, cache = project_fwd(sph)
    X, Y, Z = V[:, 0], V[:, 1], V[:, 2]
    LX, LY, LZ = L.dot(X), L.dot(Y), L.dot(Z)
    Ex = UxLUx + X.dot(LX) - 2*Ux.dot(LX)
    Ey = UyLUy + Y.dot(LY) - 2*Uy.dot(LY)
    Ez = UzLUz + Z.dot(LZ) - 2*Uz.dot(LZ)
    E = Ex + Ey + Ez

    g_V = 2*np.stack([L.dot(X - Ux), L.dot(Y - Uy), L.dot(Z - Uz)], axis=1)
    g_sph = project_bwd(g_V, cache)

    return E, g_sph

def energy(coords):
    '''Compute the deformation energy'''
    sph = sphere(coords)
    E_smooth = smooth_energy(sph) # E_smooth is a scalar
    E_def = deformation_smooth_energy(sph) # a scalar
    E_project = project_energy(sph)
    E = 1*E_smooth + 10*E_def + 1*E_project

    return E

def energy_grad(coords):
    '''Energy and its analytic gradient wrt coords, for fmin_l_bfgs_b(..., approx_grad=False)'''
    global _last_E

    sph, pre, nrm = sphere_fwd(coords, alpha=1)

    E_smooth, g_smooth = smooth_energy_grad(sph)
    E_def, g_def = deformation_smooth_energy_grad(sph)
    E_project, g_project = project_energy_grad(sph)

    E = E_smooth + 10*E_def + E_project
    g_sph = g_smooth + 10*g_def + g_project

    grad = sphere_bwd(g_sph, pre, nrm, alpha=1)

    _last_E = E
    return E, grad

def check_energy_grad(n_trials=5, scale=0.1, seed=0):
    '''Compare energy_grad() against a central finite-difference gradient at random points'''
    from scipy.optimize import check_grad
    global k

    rng = np.random.default_rng(seed)
    errors = []
    for _ in range(n_trials):
        x0 = scale * rng.standard_normal(3*k)
        err = check_grad(
            lambda x: energy_grad(x)[0],
            lambda x: energy_grad(x)[1],
            x0,
        )
        errors.append(err)
        print(f"gradient check error: {err:.3e}")
    return errors

def iteration(x):
    '''Function called after every iteration of the minimisation algorithm'''
    global it, _last_E

    it = it + 1
    print("iter: %i, energy: %f"%(it,_last_E))

def read_triangle_mesh(mesh_path):
    '''read triangle mesh, gunzip if necessary'''
    verts, tris = None, None
    if os.path.exists(mesh_path):
        verts, tris = igl.read_triangle_mesh(mesh_path)
    else:
        if os.path.exists(f"{mesh_path}.gz"):
            out = sp.run([
                "gunzip", f"{mesh_path}.gz"
            ], capture_output=True, check=True)
            print(out)
            verts, tris = igl.read_triangle_mesh(mesh_path)
            out = sp.run([
                "gzip", mesh_path
            ], capture_output=True, check=True)
            print(out)
    if verts is None or tris is None:
        raise ValueError(f"Unable to open mesh at {mesh_path}")

    return verts, tris

def load_data(path_ref, path_mov, path_morph):
    # specific paths
    path_vref = path_ref + "/surf.ply"
    path_vmov = path_mov + "/surf.ply"
    path_sref = path_ref + "/surf.sphere.ply"
    path_smov = path_mov + "/surf.sphere.ply"
    path_rotref = path_ref + "/rotation.txt"
    path_rotmov = path_mov + "/rotation.txt"

    # load meshes
    Vref, Fref = read_triangle_mesh(path_vref)
    Vmov, Fmov = read_triangle_mesh(path_vmov)
    Sref, Fref = read_triangle_mesh(path_sref)
    Smov, Fmov = read_triangle_mesh(path_smov)
    Smor, Fmor = read_triangle_mesh(path_morph)

    # load and apply rotations
    if os.path.exists(path_rotref):
        rot = np.loadtxt(path_rotref)[:3,:3]
        Sref = Sref.dot(rot)
    if os.path.exists(path_rotmov):
        rot = np.loadtxt(path_rotmov)[:3,:3]
        Smov = Smov.dot(rot)

    return (Vref, Fref, Vmov, Fmov,
        Sref, Fref, Smov, Fmov,
        Smor, Fmor)

def preparation(meshes):
    global evecs, k, L
    global Smov, Fmov, Sref, Fref, Vref
    global Ux, Uy, Uz, UxLUx, UyLUy, UzLUz

    (Vref, Fref, Vmov, Fmov,
    Sref, Fref, Smov, Fmov,
    Smor, _) = meshes

    # create reference grids
    create_ref_grids()

    # Compute uniform Laplacian matrix
    A = igl.adjacency_matrix(Fmov)

    L = scipy.sparse.csgraph.laplacian(A).astype(float).tocsc()

    # Eigenpairs of the uniform Laplacian
    k = 100
    print("Using " + str(k) + " eigenvectors")
    _, evecs = eigsh(L, k, sigma=0, which='LM')

    # Initial deformation field guess
    delta = Smor - Smov
    a = delta[:,0].T.dot(evecs)
    b = delta[:,1].T.dot(evecs)
    c = delta[:,2].T.dot(evecs)
    abc = np.concatenate((a, b, c))

    # Constant part of the deformation energy function
    Ux = Vmov[:,0]
    Uy = Vmov[:,1]
    Uz = Vmov[:,2]
    UxLUx = Ux.T.dot(L.dot(Ux))
    UyLUy = Uy.T.dot(L.dot(Uy))
    UzLUz = Uz.T.dot(L.dot(Uz))

    return abc

def minimisation(abc):
    global it

    # Call the minimisation algorithm using the analytic gradient (energy_grad
    # returns (E, dE/dcoords) directly, so approx_grad is left at its default False)
    it = 0
    x, f, d = fmin_l_bfgs_b(energy_grad, x0=abc, callback=iteration)

    if d['warnflag'] == 0:
        print(f"converged after {d['nit']} iterations, energy = {f:.6f}")
    else:
        task = d['task']
        if isinstance(task, bytes):
            task = task.decode()
        print(f"WARNING: did not converge (warnflag={d['warnflag']}, {task})")

    return x

def matchmesh(meshes):
    '''Match two meshes'''
    abc = preparation(meshes)
    x = minimisation(abc)
    return x


def main(path_ref, path_mov, path_morph, out_dir, nsteps=1):
    global Fmov

    print(f"""
   ref: {path_ref}
   mov: {path_mov}
 guess: {path_morph}
   out: {out_dir}
nsteps: {nsteps}
""")

    # Load input meshes
    meshes = load_data(path_ref, path_mov, path_morph)

    for step in range(nsteps):
        # Get the linear coombination of mesh Laplacian eigenvectors that minimises distortion
        x = matchmesh(meshes)

        # Compute the resulting sphere using the whole deformation
        sph = sphere(x)

        # Compute the resulting sphere using a fraction of the whole deformation
        partial_sph = sphere(x, 1/(nsteps-step))

        # Save the resulting morph sphere and the resulting E_projectd mesh
        igl.write_triangle_mesh(
            f"{out_dir}/surf.{step}.sphere.ply", sph, Fmov, encoding=igl.pyigl_core.FileEncoding.Ascii)
        igl.write_triangle_mesh(
            f"{out_dir}/surf.{step}.ply", project(sph), Fmov, encoding=igl.pyigl_core.FileEncoding.Ascii)
        igl.write_triangle_mesh(
            f"{out_dir}/surf.{step}.sphere.ply", partial_sph, Fmov, encoding=igl.pyigl_core.FileEncoding.Ascii)
        igl.write_triangle_mesh(
            f"{out_dir}/surf.{step}.ply", project(partial_sph), Fmov, encoding=igl.pyigl_core.FileEncoding.Ascii)

        meshes = (meshes[0], meshes[1], project(partial_sph),
        meshes[3], meshes[4], meshes[5], partial_sph,
        meshes[7], meshes[8], meshes[9])

if __name__ == "__main__":
    if len(sys.argv) == 5:
        _, _path_ref, _path_mov, _path_morph, _out_dir = sys.argv
        main(_path_ref, _path_mov, _path_morph, _out_dir, nsteps=1)
    elif len(sys.argv) == 6:
        _, _path_ref, _path_mov, _path_morph, _out_dir, nsteps = sys.argv
        main(_path_ref, _path_mov, _path_morph, _out_dir, nsteps=int(nsteps))
    else:
        print("""
Usage:
python matchmesh path_ref path_mov path_guess out_dir [nsteps]
      """)

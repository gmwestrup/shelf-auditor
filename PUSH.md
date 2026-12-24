# Putting this on GitHub

**First time, with GitHub Desktop**
1. Unzip the package and put the `shelf-auditor` folder where you keep your other repositories.
2. **File > Add local repository**, choose the `shelf-auditor` folder, then **Add repository**.
3. Press **Publish repository**. Keep the name `shelf-auditor`. Untick "Keep this code private" if you want it public.
4. On GitHub, the **Actions** tab runs the tests and builds the Docker image.

To let Portainer download the image without signing in, open the package on GitHub (your profile > **Packages** >
`shelf-auditor` > **Package settings**) and change its visibility to Public.

**Later versions:** copy the new files over this folder, commit, and press **Push origin**. To give a version its own
Docker tag, right-click the commit in **History**, choose **Create tag**, type for example `v1.2.0`, and push again.
